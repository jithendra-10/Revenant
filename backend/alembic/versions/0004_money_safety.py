"""money safety: work queues, double-entry ledger, disputes, contact limits

Money that was already recovered is copied into the new ledger.

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

_TIME = sa.DateTime(timezone=True)


def _queue_columns() -> list[sa.Column]:
    return [
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", _TIME, nullable=True),
        sa.Column("locked_until", _TIME, nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("finished_at", _TIME, nullable=True),
    ]


_QUEUE_NAMES = ("attempts", "next_attempt_at", "locked_until", "last_error", "finished_at")


def upgrade() -> None:
    # Batch mode, because SQLite cannot alter a column in place.
    with op.batch_alter_table("recovery_cases") as batch:
        batch.add_column(sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
        batch.add_column(sa.Column("dedupe_key", sa.String(), nullable=True))
        batch.add_column(sa.Column("invoice_id", sa.String(), nullable=True))
        batch.add_column(sa.Column("clock_from", _TIME, nullable=True))
    with op.batch_alter_table("recovery_cases") as batch:
        batch.alter_column("version", server_default=None)
        batch.create_unique_constraint("uq_recovery_cases_dedupe_key", ["dedupe_key"])

    with op.batch_alter_table("event_store") as batch:
        batch.add_column(sa.Column("status", sa.String(), nullable=False, server_default="done"))
        batch.add_column(sa.Column("normalized", sa.JSON(), nullable=True))
        for column in _queue_columns():
            batch.add_column(column)
    # The old rows lack the normalized event, so they cannot be run again here.
    # If the provider sends one again, it is.
    op.execute(
        sa.text(
            "UPDATE event_store SET status = 'failed', last_error = 'Not processed before the upgrade' "
            "WHERE processed = :no"
        ).bindparams(sa.bindparam("no", False, type_=sa.Boolean()))
    )
    with op.batch_alter_table("event_store") as batch:
        batch.alter_column("status", server_default=None)
        batch.alter_column("attempts", server_default=None)
        batch.drop_column("processed")
        batch.create_index("ix_event_store_status", ["status"])

    with op.batch_alter_table("action_records") as batch:
        for column in _queue_columns():
            batch.add_column(column)
    with op.batch_alter_table("action_records") as batch:
        batch.alter_column("attempts", server_default=None)
        batch.create_index("ix_action_records_status", ["status"])

    op.create_table(
        "customer_contacts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("customer_key", sa.String(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("action_id", sa.String(), nullable=False, unique=True),
        sa.Column("created_at", _TIME, nullable=False),
        sa.UniqueConstraint("customer_key", "number", name="uq_customer_contacts_number"),
    )
    transactions = op.create_table(
        "ledger_transactions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("reference", sa.String(), nullable=False),
        sa.Column("case_id", sa.String(), nullable=False),
        sa.Column("payment_id", sa.String(), nullable=False),
        sa.Column("currency", sa.String(), nullable=False),
        sa.Column("verified_by", sa.String(), nullable=False),
        sa.Column("demo_data", sa.Boolean(), nullable=False),
        sa.Column("created_at", _TIME, nullable=False),
        sa.UniqueConstraint("provider", "kind", "reference", name="uq_ledger_transactions_reference"),
    )
    op.create_index("ix_ledger_transactions_case_id", "ledger_transactions", ["case_id"])
    op.create_index("ix_ledger_transactions_payment_id", "ledger_transactions", ["payment_id"])
    lines = op.create_table(
        "ledger_lines",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("transaction_id", sa.String(), sa.ForeignKey("ledger_transactions.id"), nullable=False),
        sa.Column("account", sa.String(), nullable=False),
        sa.Column("amount", sa.Integer(), nullable=False),
    )
    op.create_index("ix_ledger_lines_transaction_id", "ledger_lines", ["transaction_id"])
    op.create_table(
        "disputes",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("dispute_id", sa.String(), nullable=False),
        sa.Column("payment_id", sa.String(), nullable=True),
        sa.Column("case_id", sa.String(), nullable=True),
        sa.Column("customer_email", sa.String(), nullable=True),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("booked_amount", sa.Integer(), nullable=False),
        sa.Column("created_at", _TIME, nullable=False),
        sa.Column("updated_at", _TIME, nullable=False),
        sa.UniqueConstraint("provider", "dispute_id", name="uq_disputes_provider_dispute"),
    )
    op.create_index("ix_disputes_payment_id", "disputes", ["payment_id"])
    op.create_index("ix_disputes_case_id", "disputes", ["case_id"])
    op.create_table(
        "reconciliation_runs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("started_at", _TIME, nullable=False),
        sa.Column("finished_at", _TIME, nullable=True),
        sa.Column("checked", sa.Integer(), nullable=False),
        sa.Column("not_checked", sa.Integer(), nullable=False),
        sa.Column("issues", sa.JSON(), nullable=False),
    )
    _copy_old_ledger(transactions, lines)


def _copy_old_ledger(transactions: sa.Table, lines: sa.Table) -> None:
    old = sa.table(
        "recovery_ledger",
        sa.column("id", sa.String),
        sa.column("provider", sa.String),
        sa.column("payment_id", sa.String),
        sa.column("case_id", sa.String),
        sa.column("currency", sa.String),
        sa.column("verified_by", sa.String),
        sa.column("demo_data", sa.Boolean),
        sa.column("recovered_amount", sa.Integer),
        sa.column("verified_at", _TIME),
    )
    connection = op.get_bind()
    copied = set()
    for row in connection.execute(sa.select(old).order_by(old.c.verified_at)).mappings().all():
        reference = row["payment_id"] or row["id"]
        if row["recovered_amount"] <= 0 or (row["provider"], reference) in copied:
            continue
        copied.add((row["provider"], reference))
        transaction_id = f"txn_{row['id']}"
        connection.execute(
            transactions.insert().values(
                id=transaction_id,
                kind="payment",
                provider=row["provider"],
                reference=reference,
                payment_id=reference,
                case_id=row["case_id"],
                currency=row["currency"],
                verified_by=row["verified_by"],
                demo_data=row["demo_data"],
                created_at=row["verified_at"],
            )
        )
        amount = row["recovered_amount"]
        for account, signed in (("PROVIDER_BALANCE", amount), ("RECOVERED_PAYMENTS", -amount)):
            connection.execute(
                lines.insert().values(
                    id=f"line_{row['id']}_{account.lower()}",
                    transaction_id=transaction_id,
                    account=account,
                    amount=signed,
                )
            )


def downgrade() -> None:
    for table in (
        "reconciliation_runs",
        "disputes",
        "ledger_lines",
        "ledger_transactions",
        "customer_contacts",
    ):
        op.drop_table(table)
    with op.batch_alter_table("action_records") as batch:
        batch.drop_index("ix_action_records_status")
        for name in _QUEUE_NAMES:
            batch.drop_column(name)
    with op.batch_alter_table("event_store") as batch:
        batch.add_column(sa.Column("processed", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute(
        sa.text("UPDATE event_store SET processed = :yes WHERE status = 'done'").bindparams(
            sa.bindparam("yes", True, type_=sa.Boolean())
        )
    )
    with op.batch_alter_table("event_store") as batch:
        batch.drop_index("ix_event_store_status")
        batch.alter_column("processed", server_default=None)
        for name in ("status", "normalized", *_QUEUE_NAMES):
            batch.drop_column(name)
    with op.batch_alter_table("recovery_cases") as batch:
        batch.drop_constraint("uq_recovery_cases_dedupe_key", type_="unique")
        for name in ("version", "dedupe_key", "invoice_id", "clock_from"):
            batch.drop_column(name)
