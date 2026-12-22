"""cards whose autopay pays the full statement

Revision ID: 0021_autopay_full
Revises: 0020_budget_alert_levels
Create Date: 2026-12-22
"""
from alembic import op
import sqlalchemy as sa

revision = "0021_autopay_full"
down_revision = "0020_budget_alert_levels"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "accounts",
        sa.Column("autopay_full", sa.Boolean(), server_default="false", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("accounts", "autopay_full")
