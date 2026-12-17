"""Create payments, payment_state_history, account_blocks, and audit_logs tables.

Revision ID: 0006
Revises: 0005
"""

import sqlalchemy as sa

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

MONEY = sa.Numeric(12, 2)


def upgrade() -> None:
    op.create_table(
        "payments",
        sa.Column("payment_id", sa.Integer(), primary_key=True),
        sa.Column("reference", sa.String(64), nullable=False, unique=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column(
            "customer_id",
            sa.Integer(),
            sa.ForeignKey("customers.customer_id"),
            nullable=False,
        ),
        sa.Column(
            "wallet_id",
            sa.Integer(),
            sa.ForeignKey("wallets.wallet_id"),
            nullable=False,
        ),
        sa.Column(
            "biller_id",
            sa.Integer(),
            sa.ForeignKey("billers.biller_id"),
            nullable=False,
        ),
        sa.Column(
            "service_id",
            sa.Integer(),
            sa.ForeignKey("services.service_id"),
            nullable=False,
        ),
        sa.Column(
            "agent_id",
            sa.Integer(),
            sa.ForeignKey("customers.customer_id"),
            nullable=True,
        ),
        sa.Column("account_ref", sa.String(100), nullable=False),
        sa.Column("bill_amount", MONEY, nullable=False),
        sa.Column("fee_amount", MONEY, nullable=False),
        sa.Column("total_amount", MONEY, nullable=False),
        sa.Column("state", sa.String(30), nullable=False, server_default="Initiated"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("biller_reference", sa.String(100), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "customer_id",
            "idempotency_key",
            name="uq_payments_customer_idempotency",
        ),
        sa.CheckConstraint("bill_amount >= 0", name="ck_payments_bill_amount_non_negative"),
        sa.CheckConstraint("fee_amount >= 0", name="ck_payments_fee_amount_non_negative"),
        sa.CheckConstraint("total_amount >= 0", name="ck_payments_total_amount_non_negative"),
    )
    op.create_index(
        "ix_payments_customer_created_at",
        "payments",
        ["customer_id", "created_at"],
    )
    op.create_index(
        "ix_payments_biller_created_at",
        "payments",
        ["biller_id", "created_at"],
    )
    op.create_index("ix_payments_wallet_id", "payments", ["wallet_id"])

    op.create_table(
        "payment_state_history",
        sa.Column("history_id", sa.Integer(), primary_key=True),
        sa.Column(
            "payment_id",
            sa.Integer(),
            sa.ForeignKey("payments.payment_id"),
            nullable=False,
        ),
        sa.Column("from_state", sa.String(30), nullable=True),
        sa.Column("to_state", sa.String(30), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_payment_state_history_payment_id",
        "payment_state_history",
        ["payment_id"],
    )

    op.create_table(
        "account_blocks",
        sa.Column(
            "customer_id",
            sa.Integer(),
            sa.ForeignKey("customers.customer_id"),
            primary_key=True,
        ),
        sa.Column("blocked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    op.create_table(
        "audit_logs",
        sa.Column("audit_id", sa.Integer(), primary_key=True),
        sa.Column(
            "actor_id",
            sa.Integer(),
            sa.ForeignKey("customers.customer_id"),
            nullable=True,
        ),
        sa.Column("actor_role", sa.String(30), nullable=False),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("target_type", sa.String(30), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=False),
        sa.Column("old_value", sa.Text(), nullable=True),
        sa.Column("new_value", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_audit_logs_actor_id", "audit_logs", ["actor_id"])
    op.create_index("ix_audit_logs_target", "audit_logs", ["target_type", "target_id"])


def downgrade() -> None:
    op.drop_index("ix_audit_logs_target", table_name="audit_logs")
    op.drop_index("ix_audit_logs_actor_id", table_name="audit_logs")
    op.drop_table("audit_logs")
    op.drop_table("account_blocks")
    op.drop_index("ix_payment_state_history_payment_id", table_name="payment_state_history")
    op.drop_table("payment_state_history")
    op.drop_index("ix_payments_wallet_id", table_name="payments")
    op.drop_index("ix_payments_biller_created_at", table_name="payments")
    op.drop_index("ix_payments_customer_created_at", table_name="payments")
    op.drop_table("payments")
