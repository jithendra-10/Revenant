"""accounts, sealed audit log, encrypted customer data

Needs DATA_KEY, unless this is a demo. Existing customer data is encrypted, and
existing audit rows are sealed as they are now: the chain says nothing about
changes made before this migration.

The downgrade decrypts again. The keys that replaced emails, phones and cards in
`payment_attempts` and `customer_contacts` cannot be turned back, so the fraud
rules and contact limits then forget their history.

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa

from app import crypto
from app.db.audit_chain import FIELDS, FIRST, row_hash


revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

_BATCH = 500
_ENCRYPTED = {
    "recovery_cases": ("customer_email", "customer_phone"),
    "tracked_orders": ("customer_email", "customer_phone"),
    "disputes": ("customer_email",),
    "event_store": ("payload", "normalized"),
}
_JSON_NULLABLE = {"payload": False, "normalized": True}
_FOUND_BY_EMAIL = ("recovery_cases", "disputes")


def _rewrite(table: str, columns: tuple[str, ...], change) -> None:
    """`change(row)` returns the new values of one row."""
    db = op.get_bind()
    t = sa.table(table, sa.column("id"), *(sa.column(c, sa.Text) for c in columns))
    last = ""
    while rows := db.execute(
        sa.select(t.c.id, *(t.c[c] for c in columns if c != "customer_email_key"))
        .where(t.c.id > last)
        .order_by(t.c.id)
        .limit(_BATCH)
    ).all():
        for row in rows:
            db.execute(t.update().where(t.c.id == row.id).values(**change(row)))
        last = rows[-1].id


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("password_hash", sa.String(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("demo", sa.Boolean(), nullable=False),
        sa.Column("failed_logins", sa.Integer(), nullable=False),
        sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("username"),
    )
    op.create_table(
        "user_sessions",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])

    for table, columns in _ENCRYPTED.items():
        with op.batch_alter_table(table) as batch:
            for column in columns:
                if column in _JSON_NULLABLE:
                    batch.alter_column(
                        column,
                        existing_type=sa.JSON(),
                        type_=sa.Text(),
                        existing_nullable=_JSON_NULLABLE[column],
                        postgresql_using=f"{column}::text",
                    )
                else:
                    batch.alter_column(
                        column, existing_type=sa.String(), type_=sa.Text(), existing_nullable=True
                    )
            if table in _FOUND_BY_EMAIL:
                batch.add_column(sa.Column("customer_email_key", sa.String(), nullable=True))
                batch.create_index(f"ix_{table}_customer_email_key", ["customer_email_key"])

        def encrypt(row, table=table, columns=columns) -> dict:
            values = {c: getattr(row, c) for c in columns}
            new = {c: v if v is None else crypto.encrypt(v, f"{table}.{c}") for c, v in values.items()}
            if table in _FOUND_BY_EMAIL:
                new["customer_email_key"] = crypto.email_key(values["customer_email"])
            return new

        _rewrite(table, (*columns, "customer_email_key") if table in _FOUND_BY_EMAIL else columns, encrypt)

    _rewrite("customer_contacts", ("customer_key",), lambda r: {"customer_key": crypto.email_key(r.customer_key)})
    _rewrite(
        "payment_attempts",
        ("email_key", "phone_key", "instrument_key"),
        lambda r: {
            "email_key": crypto.email_key(r.email_key),
            "phone_key": r.phone_key and crypto.lookup_key("phone", r.phone_key),
            "instrument_key": r.instrument_key and crypto.lookup_key("instrument", r.instrument_key),
        },
    )

    with op.batch_alter_table("audit_log") as batch:
        batch.add_column(sa.Column("seq", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("hash", sa.String(), nullable=True))
        batch.create_unique_constraint("uq_audit_log_seq", ["seq"])
    _seal_audit_log()


def _seal_audit_log() -> None:
    db = op.get_bind()
    types = {"event_metadata": sa.JSON(), "timestamp": sa.DateTime(timezone=True)}
    t = sa.table(
        "audit_log",
        *(sa.column(name, types.get(name, sa.String())) for name in FIELDS),
        sa.column("seq", sa.Integer()),
        sa.column("hash", sa.String()),
    )
    seq, previous = 0, FIRST
    ids = db.scalars(sa.select(t.c.id).order_by(t.c.timestamp, t.c.id)).all()
    for start in range(0, len(ids), _BATCH):
        part = ids[start : start + _BATCH]
        rows = {r.id: r for r in db.execute(sa.select(t).where(t.c.id.in_(part)))}
        for row_id in part:
            seq += 1
            previous = row_hash(previous, seq, rows[row_id])
            db.execute(t.update().where(t.c.id == row_id).values(seq=seq, hash=previous))


def downgrade() -> None:
    with op.batch_alter_table("audit_log") as batch:
        batch.drop_constraint("uq_audit_log_seq", type_="unique")
        batch.drop_column("hash")
        batch.drop_column("seq")

    for table, columns in _ENCRYPTED.items():

        def decrypt(row, table=table, columns=columns) -> dict:
            values = {c: getattr(row, c) for c in columns}
            return {c: v if v is None else crypto.decrypt(v, f"{table}.{c}") for c, v in values.items()}

        _rewrite(table, columns, decrypt)
        with op.batch_alter_table(table) as batch:
            if table in _FOUND_BY_EMAIL:
                batch.drop_index(f"ix_{table}_customer_email_key")
                batch.drop_column("customer_email_key")
            for column in columns:
                if column in _JSON_NULLABLE:
                    batch.alter_column(
                        column,
                        existing_type=sa.Text(),
                        type_=sa.JSON(),
                        existing_nullable=_JSON_NULLABLE[column],
                        postgresql_using=f"{column}::json",
                    )
                else:
                    batch.alter_column(
                        column, existing_type=sa.Text(), type_=sa.String(), existing_nullable=True
                    )

    op.drop_index("ix_user_sessions_user_id", table_name="user_sessions")
    op.drop_table("user_sessions")
    op.drop_table("users")
