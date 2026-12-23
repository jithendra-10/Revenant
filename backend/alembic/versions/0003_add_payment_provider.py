"""add payment provider

Every existing row came from Razorpay. Event and order ids are now unique per
provider.

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_TABLES = ("recovery_cases", "event_store", "recovery_ledger", "tracked_orders")
_UNIQUE = {
    "event_store": ("event_id", "ix_event_store_event_id", "uq_event_store_provider_event"),
    "tracked_orders": ("order_id", "ix_tracked_orders_order_id", "uq_tracked_orders_provider_order"),
}


def upgrade() -> None:
    for table in _TABLES:
        # Batch mode, because SQLite cannot alter a column in place.
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("provider", sa.String(), nullable=False, server_default="razorpay"))
        with op.batch_alter_table(table) as batch:
            # The default was only for old rows: new code must name the provider.
            batch.alter_column("provider", server_default=None)
            if table in _UNIQUE:
                column, index, constraint = _UNIQUE[table]
                batch.drop_index(index)
                batch.create_unique_constraint(constraint, ["provider", column])
    op.execute("UPDATE recovery_ledger SET verified_by = 'razorpay_webhook' WHERE verified_by IS NULL")


def downgrade() -> None:
    for table in _TABLES:
        with op.batch_alter_table(table) as batch:
            if table in _UNIQUE:
                column, index, constraint = _UNIQUE[table]
                batch.drop_constraint(constraint, type_="unique")
                batch.create_index(index, [column], unique=True)
            batch.drop_column("provider")
