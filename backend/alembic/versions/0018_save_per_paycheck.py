"""put a set amount into savings each payday, on top of its bills

Revision ID: 0018_save_per_paycheck
Revises: 0017_budgets
Create Date: 2026-12-21
"""
from alembic import op
import sqlalchemy as sa

revision = "0018_save_per_paycheck"
down_revision = "0017_budgets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("save_per_paycheck", sa.Numeric(14, 2), nullable=True))
    op.add_column(
        "accounts",
        sa.Column("reserved_base", sa.Numeric(14, 2), server_default="0", nullable=False),
    )
    op.add_column("accounts", sa.Column("reserved_since", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("accounts", "reserved_since")
    op.drop_column("accounts", "reserved_base")
    op.drop_column("accounts", "save_per_paycheck")
