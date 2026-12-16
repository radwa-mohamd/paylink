"""Unique reference per wallet and entry type, so retries cannot repeat a ledger entry.

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_ledger_reference",
        "ledger_entries",
        ["wallet_id", "entry_type", "reference_type", "reference_id"],
        unique=True,
        postgresql_where=sa.text("reference_type IS NOT NULL AND reference_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_ledger_reference", table_name="ledger_entries")