"""payday savings that payroll sends straight to the savings account

Revision ID: 0019_savings_direct_deposit
Revises: 0018_save_per_paycheck
Create Date: 2026-12-21
"""
from alembic import op
import sqlalchemy as sa

revision = "0019_savings_direct_deposit"
down_revision = "0018_save_per_paycheck"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("save_deposit_since", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("accounts", "save_deposit_since")
