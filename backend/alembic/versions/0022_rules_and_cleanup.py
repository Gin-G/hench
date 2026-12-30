"""encrypt rule patterns; drop the unused alerted_transactions table

A rule's pattern names a merchant, so it is encrypted like the names it is
matched against: the column becomes text here and ``python -m app.cli
encrypt``, which runs right after the migrations, rewrites it.

alerted_transactions has not been read since 0020, when budget alerts went by
percent spent.

Revision ID: 0022_rules_and_cleanup
Revises: 0021_autopay_full
Create Date: 2026-12-30
"""
from alembic import op
import sqlalchemy as sa

revision = "0022_rules_and_cleanup"
down_revision = "0021_autopay_full"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("rules", "pattern", type_=sa.Text(), existing_type=sa.String(), existing_nullable=False)
    op.drop_table("alerted_transactions")


def downgrade() -> None:
    # Patterns stay encrypted: the version before this would not match them.
    op.create_table(
        "alerted_transactions",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("transaction_id", sa.String(), primary_key=True),
        sa.Column("seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.alter_column("rules", "pattern", type_=sa.String(), existing_type=sa.Text(), existing_nullable=False)
