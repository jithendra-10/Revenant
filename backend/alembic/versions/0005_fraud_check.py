"""fraud check: payment attempt history, and the risk found for each case

Revision ID: 0005
Revises: 0004
"""
from alembic import op
import sqlalchemy as sa


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("recovery_cases") as batch:
        batch.add_column(sa.Column("fraud_level", sa.String(), nullable=True))
        batch.add_column(sa.Column("fraud_reasons", sa.JSON(), nullable=True))

    op.create_table(
        "payment_attempts",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("payment_id", sa.String(), nullable=False),
        sa.Column("case_id", sa.String(), nullable=True),
        sa.Column("email_key", sa.String(), nullable=True),
        sa.Column("phone_key", sa.String(), nullable=True),
        sa.Column("instrument_key", sa.String(), nullable=True),
        sa.Column("amount", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(), nullable=False),
        sa.Column("captured", sa.Boolean(), nullable=False),
        sa.Column("failure_code", sa.String(), nullable=True),
        sa.Column("failure_reason", sa.String(), nullable=True),
        sa.Column("outage", sa.Boolean(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("payment_id", "case_id", "email_key", "phone_key", "instrument_key", "occurred_at"):
        op.create_index(f"ix_payment_attempts_{column}", "payment_attempts", [column])


def downgrade() -> None:
    op.drop_table("payment_attempts")
    with op.batch_alter_table("recovery_cases") as batch:
        batch.drop_column("fraud_reasons")
        batch.drop_column("fraud_level")
