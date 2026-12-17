"""Database repository functions for payments, state history, blocks, and audit logs.

All functions operate within the caller's SQLAlchemy Session and never commit or
roll back outer transactions.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.payments.models import (
    AccountBlock,
    AuditLog,
    Payment,
    PaymentState,
    PaymentStateHistory,
)
from app.payments.state import InvalidStateTransition, PaymentStateMachine

# Provisional daily-usage states: Completed + pending holds (FundsHeld, SentToBiller, Unknown).
# Failed, Rejected, and Refunded are excluded once funds are released.
DAILY_USAGE_STATES = (
    PaymentState.FUNDS_HELD.value,
    PaymentState.SENT_TO_BILLER.value,
    PaymentState.UNKNOWN.value,
    PaymentState.COMPLETED.value,
)

SUPPORTED_CUSTOMER_STATUSES = frozenset({"ACTIVE", "BLOCKED"})
CAIRO_TZ = ZoneInfo("Africa/Cairo")

_CUSTOMERS_TABLE = sa.table(
    "customers",
    sa.column("customer_id"),
    sa.column("phone"),
    sa.column("account_type"),
    sa.column("verification_level"),
    sa.column("status"),
)

_WALLETS_TABLE = sa.table(
    "wallets",
    sa.column("wallet_id"),
    sa.column("customer_id"),
)

_BILLERS_TABLE = sa.table(
    "billers",
    sa.column("biller_id"),
    sa.column("name"),
)

_RETRY_ATTEMPTS_TABLE = sa.table(
    "retry_attempts",
    sa.column("retry_id"),
    sa.column("payment_id"),
)


@dataclass(frozen=True)
class CustomerFraudProfile:
    customer_id: int
    verification_level: str
    status: str
    blocked_until: datetime | None


@dataclass(frozen=True)
class CustomerWalletContact:
    customer_id: int
    wallet_id: int
    phone: str
    verification_level: str
    status: str


def _require_aware_utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _read_utc(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _cairo_day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """Convert an Africa/Cairo calendar day [00:00, next 00:00) into UTC bounds."""
    local_start = datetime.combine(day, time.min, tzinfo=CAIRO_TZ)
    local_end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=CAIRO_TZ)
    return local_start.astimezone(UTC), local_end.astimezone(UTC)


def _normalize_customer_status(status: str) -> str:
    if status is None:
        raise ValueError("status is required")
    if not isinstance(status, str):
        raise TypeError("status must be a string")
    normalized = status.strip().upper()
    if normalized not in SUPPORTED_CUSTOMER_STATUSES:
        raise ValueError(f"Unsupported customer status: {status}")
    return normalized


def _apply_transition(
    machine: PaymentStateMachine,
    to_state: PaymentState,
    reason: str | None,
) -> PaymentState:
    if to_state == PaymentState.FUNDS_HELD:
        return machine.hold_funds()
    if to_state == PaymentState.REJECTED:
        return machine.reject(reason=reason)
    if to_state == PaymentState.SENT_TO_BILLER:
        return machine.mark_sent()
    if to_state == PaymentState.COMPLETED:
        return machine.confirm()
    if to_state == PaymentState.FAILED:
        return machine.fail(reason=reason)
    if to_state == PaymentState.UNKNOWN:
        return machine.mark_unknown()
    if to_state == PaymentState.REFUNDED:
        return machine.refund()
    raise InvalidStateTransition(machine.state, "initiate")


def get_payment_by_idempotency_key(
    db: Session, customer_id: int, idempotency_key: str
) -> Payment | None:
    stmt = select(Payment).where(
        Payment.customer_id == customer_id,
        Payment.idempotency_key == idempotency_key,
    )
    return db.scalar(stmt)


def get_payment_by_id(
    db: Session, payment_id: int, *, for_update: bool = False
) -> Payment | None:
    stmt = select(Payment).where(Payment.payment_id == payment_id)
    if for_update:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def get_payment_by_reference(
    db: Session, reference: str, *, for_update: bool = False
) -> Payment | None:
    stmt = select(Payment).where(Payment.reference == reference)
    if for_update:
        stmt = stmt.with_for_update()
    return db.scalar(stmt)


def create_payment(
    db: Session,
    *,
    reference: str,
    idempotency_key: str,
    customer_id: int,
    wallet_id: int,
    biller_id: int,
    service_id: int,
    account_ref: str,
    bill_amount: Decimal,
    fee_amount: Decimal,
    total_amount: Decimal,
    agent_id: int | None = None,
    state: PaymentState = PaymentState.INITIATED,
    reason: str | None = None,
    created_at: datetime | None = None,
) -> Payment:
    timestamp = (
        _require_aware_utc(created_at, "created_at")
        if created_at is not None
        else datetime.now(UTC)
    )
    payment = Payment(
        reference=reference,
        idempotency_key=idempotency_key,
        customer_id=customer_id,
        wallet_id=wallet_id,
        biller_id=biller_id,
        service_id=service_id,
        agent_id=agent_id,
        account_ref=account_ref,
        bill_amount=bill_amount,
        fee_amount=fee_amount,
        total_amount=total_amount,
        state=state.value,
        reason=reason,
        created_at=timestamp,
        updated_at=timestamp,
    )
    db.add(payment)
    db.flush()

    db.add(
        PaymentStateHistory(
            payment_id=payment.payment_id,
            from_state=None,
            to_state=state.value,
            reason=reason,
            created_at=timestamp,
        )
    )
    db.flush()
    return payment


def reserve_or_get_payment(
    db: Session,
    *,
    reference: str,
    idempotency_key: str,
    customer_id: int,
    wallet_id: int,
    biller_id: int,
    service_id: int,
    account_ref: str,
    bill_amount: Decimal,
    fee_amount: Decimal,
    total_amount: Decimal,
    agent_id: int | None = None,
    state: PaymentState = PaymentState.INITIATED,
    reason: str | None = None,
    created_at: datetime | None = None,
) -> tuple[Payment, bool]:
    """Atomically create a payment or return the existing row on idempotency collision.

    Uses a SAVEPOINT so a unique constraint IntegrityError never poisons the caller's
    outer transaction. Returns (payment, created).
    """
    try:
        with db.begin_nested():
            payment = create_payment(
                db,
                reference=reference,
                idempotency_key=idempotency_key,
                customer_id=customer_id,
                wallet_id=wallet_id,
                biller_id=biller_id,
                service_id=service_id,
                account_ref=account_ref,
                bill_amount=bill_amount,
                fee_amount=fee_amount,
                total_amount=total_amount,
                agent_id=agent_id,
                state=state,
                reason=reason,
                created_at=created_at,
            )
            return payment, True
    except IntegrityError:
        existing = get_payment_by_idempotency_key(db, customer_id, idempotency_key)
        if existing is not None:
            return existing, False
        raise


def record_state_transition(
    db: Session,
    payment: Payment,
    *,
    to_state: PaymentState,
    reason: str | None = None,
    biller_reference: str | None = None,
    changed_at: datetime | None = None,
) -> Payment:
    timestamp = (
        _require_aware_utc(changed_at, "changed_at")
        if changed_at is not None
        else datetime.now(UTC)
    )
    from_state = payment.state
    machine = PaymentStateMachine.from_state(from_state, reason=payment.reason)
    next_state = _apply_transition(machine, to_state, reason)

    payment.state = next_state.value
    if reason is not None:
        payment.reason = reason
    if biller_reference is not None:
        payment.biller_reference = biller_reference
    payment.updated_at = timestamp

    db.add(
        PaymentStateHistory(
            payment_id=payment.payment_id,
            from_state=from_state,
            to_state=next_state.value,
            reason=reason,
            created_at=timestamp,
        )
    )
    db.flush()
    return payment


def get_payment_history(db: Session, payment_id: int) -> list[PaymentStateHistory]:
    stmt = (
        select(PaymentStateHistory)
        .where(PaymentStateHistory.payment_id == payment_id)
        .order_by(PaymentStateHistory.history_id)
    )
    return list(db.scalars(stmt).all())


def list_payments_for_biller_day(
    db: Session,
    biller_id: int,
    day: date,
    *,
    states: Sequence[PaymentState | str] | None = None,
) -> list[Payment]:
    """Return biller payments for an Africa/Cairo business day.

    When `states` is None, all payment states are returned (preserving backward
    compatibility). Callers such as PaymentQueryPort can pass an explicit subset
    of states to exclude payments that were never sent to the biller.
    """
    start, end = _cairo_day_bounds_utc(day)
    stmt = select(Payment).where(
        Payment.biller_id == biller_id,
        Payment.created_at >= start,
        Payment.created_at < end,
    )
    if states is not None:
        state_values = [
            s.value if isinstance(s, PaymentState) else str(s) for s in states
        ]
        if not state_values:
            return []
        stmt = stmt.where(Payment.state.in_(state_values))
    stmt = stmt.order_by(Payment.payment_id)
    return list(db.scalars(stmt).all())


def get_daily_used(db: Session, customer_id: int, day: date) -> Decimal:
    """Sum bill_amount only for Completed and active pending payments on Cairo day."""
    start, end = _cairo_day_bounds_utc(day)
    stmt = select(func.coalesce(func.sum(Payment.bill_amount), Decimal("0.00"))).where(
        Payment.customer_id == customer_id,
        Payment.created_at >= start,
        Payment.created_at < end,
        Payment.state.in_(DAILY_USAGE_STATES),
    )
    total = db.scalar(stmt)
    if total is None:
        return Decimal("0.00")
    return Decimal(str(total)).quantize(Decimal("0.01"))


def get_recent_attempt_timestamps(
    db: Session,
    customer_id: int,
    since: datetime,
    *,
    include_rejected: bool = True,
    exclude_payment_id: int | None = None,
) -> list[datetime]:
    """Return distinct submission timestamps since `since` (deduped by idempotency key)."""
    aware_since = _require_aware_utc(since, "since")
    stmt = select(Payment.created_at).where(
        Payment.customer_id == customer_id,
        Payment.created_at >= aware_since,
    )
    if not include_rejected:
        stmt = stmt.where(Payment.state != PaymentState.REJECTED.value)
    if exclude_payment_id is not None:
        stmt = stmt.where(Payment.payment_id != exclude_payment_id)
    stmt = stmt.order_by(Payment.created_at)
    return [_read_utc(ts) for ts in db.scalars(stmt).all()]


def get_customer_fraud_profile(
    db: Session, customer_id: int, *, for_update: bool = False
) -> CustomerFraudProfile | None:
    """Read customer fraud state and optional temporary block.

    When `for_update=True`, locks the `customers` row (`FOR UPDATE` on PostgreSQL)
    first without outer-joining `account_blocks`, avoiding PostgreSQL's restriction
    on `FOR UPDATE` over outer joins. The caller must hold this lock in the same
    transaction until payment processing (fraud checks and hold/rejection) finishes.
    """
    customer_stmt = select(
        _CUSTOMERS_TABLE.c.customer_id,
        _CUSTOMERS_TABLE.c.verification_level,
        _CUSTOMERS_TABLE.c.status,
    ).where(_CUSTOMERS_TABLE.c.customer_id == customer_id)
    if for_update:
        customer_stmt = customer_stmt.with_for_update()

    row = db.execute(customer_stmt).first()
    if row is None:
        return None

    blocked_until = db.scalar(
        select(AccountBlock.blocked_until).where(AccountBlock.customer_id == customer_id)
    )
    return CustomerFraudProfile(
        customer_id=row.customer_id,
        verification_level=row.verification_level,
        status=row.status,
        blocked_until=_read_utc(blocked_until),
    )


def get_customer_wallet_contact(
    db: Session, customer_id: int, *, for_update: bool = False
) -> CustomerWalletContact | None:
    """Return the customer's wallet_id, phone, verification_level, and status."""
    stmt = (
        select(
            _CUSTOMERS_TABLE.c.customer_id,
            _WALLETS_TABLE.c.wallet_id,
            _CUSTOMERS_TABLE.c.phone,
            _CUSTOMERS_TABLE.c.verification_level,
            _CUSTOMERS_TABLE.c.status,
        )
        .select_from(
            _CUSTOMERS_TABLE.join(
                _WALLETS_TABLE,
                _WALLETS_TABLE.c.customer_id == _CUSTOMERS_TABLE.c.customer_id,
            )
        )
        .where(_CUSTOMERS_TABLE.c.customer_id == customer_id)
    )
    if for_update:
        stmt = stmt.with_for_update()

    row = db.execute(stmt).first()
    if row is None:
        return None
    return CustomerWalletContact(
        customer_id=row.customer_id,
        wallet_id=row.wallet_id,
        phone=row.phone,
        verification_level=row.verification_level,
        status=row.status,
    )


def set_temporary_block(
    db: Session,
    customer_id: int,
    blocked_until: datetime,
    *,
    updated_at: datetime | None = None,
) -> AccountBlock:
    """Atomically insert or extend a temporary velocity block without shortening it."""
    aware_until = _require_aware_utc(blocked_until, "blocked_until")
    timestamp = (
        _require_aware_utc(updated_at, "updated_at")
        if updated_at is not None
        else datetime.now(UTC)
    )
    upsert = text(
        "INSERT INTO account_blocks (customer_id, blocked_until, updated_at) "
        "VALUES (:customer_id, :blocked_until, :updated_at) "
        "ON CONFLICT (customer_id) DO UPDATE "
        "SET blocked_until = CASE "
        "    WHEN account_blocks.blocked_until IS NULL "
        "         OR EXCLUDED.blocked_until > account_blocks.blocked_until "
        "    THEN EXCLUDED.blocked_until "
        "    ELSE account_blocks.blocked_until "
        "END, "
        "updated_at = EXCLUDED.updated_at"
    ).bindparams(
        sa.bindparam("customer_id", type_=sa.Integer()),
        sa.bindparam("blocked_until", type_=sa.DateTime(timezone=True)),
        sa.bindparam("updated_at", type_=sa.DateTime(timezone=True)),
    )
    db.execute(
        upsert,
        {
            "customer_id": customer_id,
            "blocked_until": aware_until,
            "updated_at": timestamp,
        },
    )
    return db.scalars(
        select(AccountBlock)
        .where(AccountBlock.customer_id == customer_id)
        .execution_options(populate_existing=True)
    ).one()


def clear_temporary_block(
    db: Session,
    customer_id: int,
    *,
    updated_at: datetime | None = None,
) -> None:
    timestamp = (
        _require_aware_utc(updated_at, "updated_at")
        if updated_at is not None
        else datetime.now(UTC)
    )
    block = db.get(AccountBlock, customer_id)
    if block is None:
        return
    block.blocked_until = None
    block.updated_at = timestamp
    db.flush()


def set_customer_status(db: Session, customer_id: int, status: str) -> bool:
    normalized = _normalize_customer_status(status)
    row = db.execute(
        text(
            "UPDATE customers SET status = :status "
            "WHERE customer_id = :customer_id RETURNING customer_id"
        ),
        {"status": normalized, "customer_id": customer_id},
    ).first()
    return row is not None


def add_audit_log(
    db: Session,
    *,
    actor_id: int | None,
    actor_role: str,
    action: str,
    target_type: str,
    target_id: int,
    old_value: str | None = None,
    new_value: str | None = None,
    reason: str | None = None,
    created_at: datetime | None = None,
) -> AuditLog:
    timestamp = (
        _require_aware_utc(created_at, "created_at")
        if created_at is not None
        else datetime.now(UTC)
    )
    entry = AuditLog(
        actor_id=actor_id,
        actor_role=actor_role,
        action=action,
        target_type=target_type,
        target_id=target_id,
        old_value=old_value,
        new_value=new_value,
        reason=reason,
        created_at=timestamp,
    )
    db.add(entry)
    db.flush()
    return entry


def list_audit_logs(
    db: Session,
    *,
    target_type: str | None = None,
    target_id: int | None = None,
    actor_id: int | None = None,
) -> list[AuditLog]:
    stmt = select(AuditLog)
    if target_type is not None:
        stmt = stmt.where(AuditLog.target_type == target_type)
    if target_id is not None:
        stmt = stmt.where(AuditLog.target_id == target_id)
    if actor_id is not None:
        stmt = stmt.where(AuditLog.actor_id == actor_id)
    stmt = stmt.order_by(AuditLog.audit_id)
    return list(db.scalars(stmt).all())


def get_biller_name(db: Session, biller_id: int) -> str | None:
    """Return the biller's name by biller_id, or None if not found."""
    stmt = select(_BILLERS_TABLE.c.name).where(_BILLERS_TABLE.c.biller_id == biller_id)
    return db.execute(stmt).scalar_one_or_none()


def get_agent_wallet_id(db: Session, agent_id: int) -> int | None:
    """Return the wallet_id of an AGENT customer, or None if missing/not an agent."""
    stmt = (
        select(_WALLETS_TABLE.c.wallet_id)
        .select_from(
            _CUSTOMERS_TABLE.join(
                _WALLETS_TABLE,
                _WALLETS_TABLE.c.customer_id == _CUSTOMERS_TABLE.c.customer_id,
            )
        )
        .where(
            _CUSTOMERS_TABLE.c.customer_id == agent_id,
            _CUSTOMERS_TABLE.c.account_type == "AGENT",
        )
    )
    return db.execute(stmt).scalar_one_or_none()


def has_retry_attempts(db: Session, payment_id: int) -> bool:
    """Return True if any retry_attempts rows already exist for payment_id."""
    stmt = (
        select(_RETRY_ATTEMPTS_TABLE.c.retry_id)
        .where(_RETRY_ATTEMPTS_TABLE.c.payment_id == payment_id)
        .limit(1)
    )
    return db.execute(stmt).first() is not None


def list_stale_sent_payments(
    db: Session,
    stale_before: datetime,
    *,
    skip_locked: bool = False,
) -> list[Payment]:
    """Return SentToBiller payments whose updated_at <= stale_before."""
    aware_cutoff = _require_aware_utc(stale_before, "stale_before")
    stmt = (
        select(Payment)
        .where(
            Payment.state == PaymentState.SENT_TO_BILLER.value,
            Payment.updated_at <= aware_cutoff,
        )
        .order_by(Payment.updated_at, Payment.payment_id)
    )
    if skip_locked:
        stmt = stmt.with_for_update(skip_locked=True)
    return list(db.scalars(stmt).all())
