"""budget alerts by percent spent

Each budget keeps the highest level it has alerted on this month. The
alerted_transactions table is no longer used; it stays for now so the
previous version keeps working while this one rolls out.

Revision ID: 0020_budget_alert_levels
Revises: 0019_savings_direct_deposit
Create Date: 2026-12-22
"""
from alembic import op
import sqlalchemy as sa

revision = "0020_budget_alert_levels"
down_revision = "0019_savings_direct_deposit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("budgets", sa.Column("alerted_month", sa.Date(), nullable=True))
    op.add_column("budgets", sa.Column("alerted_pct", sa.Integer(), server_default="0", nullable=False))


def downgrade() -> None:
    op.drop_column("budgets", "alerted_pct")
    op.drop_column("budgets", "alerted_month")
