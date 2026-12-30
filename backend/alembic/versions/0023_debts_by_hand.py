"""rate and paying stream on debts entered by hand

A mortgage or loan at a lender that is not linked is a holding. These let it
stand in the debt list like any other: what it charges, and which detected
payment pays it.

Revision ID: 0023_debts_by_hand
Revises: 0022_rules_and_cleanup
Create Date: 2026-12-30
"""
from alembic import op
import sqlalchemy as sa

revision = "0023_debts_by_hand"
down_revision = "0022_rules_and_cleanup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("holdings", sa.Column("apr", sa.Numeric(7, 4), nullable=True))
    op.add_column("holdings", sa.Column("stream_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "fk_holdings_stream_id", "holdings", "recurring_streams",
        ["stream_id"], ["stream_id"], ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_holdings_stream_id", "holdings", type_="foreignkey")
    op.drop_column("holdings", "stream_id")
    op.drop_column("holdings", "apr")
