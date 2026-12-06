"""Accounts, wallet, ledger, top-ups, biller catalog, fees and promotions.
Revision ID: 0001
Revises:
"""
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Money is always an exact decimal, never float.
MONEY = sa.Numeric(12, 2)


def upgrade() -> None:
    op.create_table(
        "customers",
        sa.Column("customer_id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("phone", sa.String(20), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("account_type", sa.String(20), nullable=False, server_default="CUSTOMER"),
        sa.Column("verification_level", sa.String(20), nullable=False, server_default="BASIC"),
        sa.Column("status", sa.String(20), nullable=False, server_default="ACTIVE"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "wallets",
        sa.Column("wallet_id", sa.Integer, primary_key=True),
        sa.Column("customer_id", sa.Integer, sa.ForeignKey("customers.customer_id"), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "ledger_entries",
        sa.Column("entry_id", sa.Integer, primary_key=True),
        sa.Column("wallet_id", sa.Integer, sa.ForeignKey("wallets.wallet_id"), nullable=False),
        sa.Column("entry_type", sa.String(20), nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("reference_type", sa.String(30)),
        sa.Column("reference_id", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("amount > 0", name="ck_ledger_amount_positive"),
    )

    op.create_table(
        "top_ups",
        sa.Column("top_up_id", sa.Integer, primary_key=True),
        sa.Column("wallet_id", sa.Integer, sa.ForeignKey("wallets.wallet_id"), nullable=False),
        sa.Column("agent_id", sa.Integer, sa.ForeignKey("customers.customer_id")),
        sa.Column("method", sa.String(20), nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("amount > 0", name="ck_top_up_amount_positive"),
    )

    op.create_table(
        "billers",
        sa.Column("biller_id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "services",
        sa.Column("service_id", sa.Integer, primary_key=True),
        sa.Column("biller_id", sa.Integer, sa.ForeignKey("billers.biller_id"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("min_amount", MONEY, nullable=False),
        sa.Column("max_amount", MONEY, nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
    )

    op.create_table(
        "service_input_fields",
        sa.Column("field_id", sa.Integer, primary_key=True),
        sa.Column("service_id", sa.Integer, sa.ForeignKey("services.service_id"), nullable=False),
        sa.Column("field_name", sa.String(50), nullable=False),
        sa.Column("is_required", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("data_type", sa.String(20), nullable=False, server_default="string"),
    )

    op.create_table(
        "fee_rules",
        sa.Column("fee_rule_id", sa.Integer, primary_key=True),
        sa.Column("service_id", sa.Integer, sa.ForeignKey("services.service_id"), nullable=False),
        sa.Column("fee_type", sa.String(20), nullable=False),
        sa.Column("fixed_amount", MONEY),
        sa.Column("percentage", sa.Numeric(5, 2)),
        sa.Column("minimum_fee", MONEY),
        sa.Column("threshold_amount", MONEY),
        sa.Column("fee_below_threshold", MONEY),
        sa.Column("fee_above_threshold", MONEY),
        sa.Column("effective_from", sa.Date),
        sa.Column("effective_to", sa.Date),
    )

    op.create_table(
        "promotions",
        sa.Column("promotion_id", sa.Integer, primary_key=True),
        sa.Column("biller_id", sa.Integer, sa.ForeignKey("billers.biller_id"), nullable=False),
        sa.Column("start_date", sa.Date, nullable=False),
        sa.Column("end_date", sa.Date, nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    # Drop in reverse order, because of the foreign keys.
    op.drop_table("promotions")
    op.drop_table("fee_rules")
    op.drop_table("service_input_fields")
    op.drop_table("services")
    op.drop_table("billers")
    op.drop_table("top_ups")
    op.drop_table("ledger_entries")
    op.drop_table("wallets")
    op.drop_table("customers")