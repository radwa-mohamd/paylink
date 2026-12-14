"""Biller integration and reconciliation tables.

Revision ID: 0003
Revises: 0001   (change to 0002 once the payments migration is merged)
"""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0001"
branch_labels = None
depends_on = None

MONEY = sa.Numeric(12, 2)


def upgrade() -> None:
    op.create_table(
        "settlement_files",
        sa.Column("settlement_file_id", sa.Integer, primary_key=True),
        sa.Column("biller_id", sa.Integer, sa.ForeignKey("billers.biller_id"), nullable=False),
        sa.Column("file_date", sa.Date, nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("status", sa.String(20), nullable=False, server_default="RECEIVED"),
    )
    op.create_table(
        "settlement_rows",
        sa.Column("settlement_row_id", sa.Integer, primary_key=True),
        sa.Column("settlement_file_id", sa.Integer, sa.ForeignKey("settlement_files.settlement_file_id"), nullable=False),
        sa.Column("biller_reference", sa.String(64), nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("matched_payment_id", sa.Integer),  # FK to payments is added when that migration exists
    )
    op.create_table(
        "reconciliation_reports",
        sa.Column("report_id", sa.Integer, primary_key=True),
        sa.Column("settlement_file_id", sa.Integer, sa.ForeignKey("settlement_files.settlement_file_id"), nullable=False, unique=True),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("total_rows", sa.Integer, nullable=False),
        sa.Column("total_differences", sa.Integer, nullable=False),
    )
    op.create_table(
        "reconciliation_differences",
        sa.Column("difference_id", sa.Integer, primary_key=True),
        sa.Column("report_id", sa.Integer, sa.ForeignKey("reconciliation_reports.report_id"), nullable=False),
        sa.Column("payment_id", sa.Integer),  # nullable: the file can list a payment PayLink does not know
        sa.Column("biller_reference", sa.String(64), nullable=False),
        sa.Column("type", sa.String(30), nullable=False),
        sa.Column("review_status", sa.String(20), nullable=False, server_default="OPEN"),
    )
    op.create_table(
        "callback_logs",
        sa.Column("callback_id", sa.Integer, primary_key=True),
        sa.Column("biller_id", sa.Integer, sa.ForeignKey("billers.biller_id"), nullable=False),
        sa.Column("payment_id", sa.Integer),
        sa.Column("reference", sa.String(64)),  # null when the body could not be read
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("is_duplicate", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("signature_valid", sa.Boolean, nullable=False),
        sa.Column("payload", sa.Text, nullable=False),
    )
    # only one valid first callback per payment reference: the database enforces it
    op.create_index(
        "uq_callback_first_per_reference",
        "callback_logs",
        ["biller_id", "reference"],
        unique=True,
        postgresql_where=sa.text("is_duplicate = false AND signature_valid = true"),
    )
    op.create_table(
        "retry_attempts",
        sa.Column("retry_id", sa.Integer, primary_key=True),
        sa.Column("payment_id", sa.Integer, nullable=False),  # FK to payments is added when that migration exists
        sa.Column("reference", sa.String(64), nullable=False),
        sa.Column("biller_code", sa.String(50), nullable=False),
        sa.Column("attempt_no", sa.Integer, nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True)),
        sa.Column("outcome", sa.String(20)),
    )


def downgrade() -> None:
    op.drop_table("retry_attempts")
    op.drop_table("callback_logs")
    op.drop_table("reconciliation_differences")
    op.drop_table("reconciliation_reports")
    op.drop_table("settlement_rows")
    op.drop_table("settlement_files")
