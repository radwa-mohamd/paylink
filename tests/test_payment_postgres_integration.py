"""PostgreSQL integration tests for Role 2 (Phase A rollback + Phase B concurrency)."""
from __future__ import annotations

import threading
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.billers.base import BillerAdapter, BillerResult, BillInquiry, Outcome
from app.billers.factory import UnknownBiller
from app.billers.retry import schedule_retries
from app.database import SessionLocal
from app.fees.commission import calculate_commission
from app.payments import repository
from app.payments.models import PaymentState
from app.payments.service import (
    _PENDING_EVENTS_KEY,
    IdempotencyConflictError,
    PaymentError,
    PaymentOutcomePortAdapter,
    PaymentQueryPortAdapter,
    PaymentService,
)
from app.reconciliation.models import PaymentRecord
from app.wallet.repository import add_entry, get_balances, hold_funds


class _FakeBillerAdapter(BillerAdapter):
    def __init__(
        self,
        *,
        inquiry_amount: Decimal = Decimal("100.00"),
        pay_result: BillerResult | None = None,
    ) -> None:
        self.inquiry_amount = inquiry_amount
        self.pay_result = (
            pay_result
            if pay_result is not None
            else BillerResult(Outcome.CONFIRMED, biller_reference="PG-EXT-1")
        )

    def inquire(self, account_ref: str) -> BillInquiry:
        return BillInquiry(amount_due=self.inquiry_amount)

    def pay(self, reference: str, amount: Decimal) -> BillerResult:
        return self.pay_result

    def query_status(self, reference: str) -> BillerResult:
        return self.pay_result


class _FakeBillerFactory:
    def __init__(self, adapters: dict[str, BillerAdapter]) -> None:
        self._adapters = adapters

    def for_biller(self, code: str) -> BillerAdapter:
        if code not in self._adapters:
            raise UnknownBiller(code)
        return self._adapters[code]


def _unique_token() -> str:
    return uuid.uuid4().hex[:8]


def _seed_pg_prerequisites(db: Session, *, wallet_balance: Decimal = Decimal("500.00")) -> dict:
    token = _unique_token()
    cust_phone = f"0199{token[:7]}"
    other_phone = f"0198{token[:7]}"
    agent_phone = f"0197{token[:7]}"
    biller_name = f"ElectroCoPG_{token}"

    customer_id = db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash, account_type, "
            "verification_level, status) "
            "VALUES ('PG Customer', :phone, 'hash', 'CUSTOMER', 'BASIC', 'ACTIVE') "
            "RETURNING customer_id"
        ),
        {"phone": cust_phone},
    ).scalar_one()
    wallet_id = db.execute(
        text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
        {"c": customer_id},
    ).scalar_one()
    if wallet_balance > 0:
        add_entry(db, wallet_id, "TOP_UP", wallet_balance)

    other_customer_id = db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash, account_type, "
            "verification_level, status) "
            "VALUES ('PG Other', :phone, 'hash', 'CUSTOMER', 'VERIFIED', 'ACTIVE') "
            "RETURNING customer_id"
        ),
        {"phone": other_phone},
    ).scalar_one()
    other_wallet_id = db.execute(
        text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
        {"c": other_customer_id},
    ).scalar_one()

    agent_id = db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash, account_type, "
            "verification_level, status) "
            "VALUES ('PG Agent', :phone, 'hash', 'AGENT', 'VERIFIED', 'ACTIVE') "
            "RETURNING customer_id"
        ),
        {"phone": agent_phone},
    ).scalar_one()
    agent_wallet_id = db.execute(
        text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
        {"c": agent_id},
    ).scalar_one()

    biller_id = db.execute(
        text("INSERT INTO billers (name) VALUES (:name) RETURNING biller_id"),
        {"name": biller_name},
    ).scalar_one()
    service_id = db.execute(
        text(
            "INSERT INTO services (biller_id, name, min_amount, max_amount) "
            "VALUES (:b, 'Electricity', 5.00, 10000.00) RETURNING service_id"
        ),
        {"b": biller_id},
    ).scalar_one()
    db.execute(
        text(
            "INSERT INTO fee_rules (service_id, fee_type, fixed_amount) "
            "VALUES (:s, 'FIXED', 2.50)"
        ),
        {"s": service_id},
    )
    db.flush()

    return {
        "token": token,
        "cust_phone": cust_phone,
        "biller_name": biller_name,
        "customer_id": customer_id,
        "wallet_id": wallet_id,
        "other_customer_id": other_customer_id,
        "other_wallet_id": other_wallet_id,
        "agent_id": agent_id,
        "agent_wallet_id": agent_wallet_id,
        "biller_id": biller_id,
        "service_id": service_id,
    }


def test_pg_numeric_timestamptz_constraints_and_state_history(db: Session):
    ids = _seed_pg_prerequisites(db)
    tok = ids["token"]
    created_at = datetime(2026, 12, 15, 10, 0, 12, 345678, tzinfo=UTC)

    payment = repository.create_payment(
        db,
        reference=f"PL-PGA-{tok}-1",
        idempotency_key=f"idem-{tok}-1",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        agent_id=ids["agent_id"],
        account_ref="MTR-PG-1",
        bill_amount=Decimal("350.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("352.50"),
        created_at=created_at,
    )
    payment_id = payment.payment_id

    # Force a fresh read from PostgreSQL to verify native Numeric(12,2) and TIMESTAMPTZ types.
    db.expire_all()
    loaded = repository.get_payment_by_reference(db, f"PL-PGA-{tok}-1", for_update=True)
    assert loaded is not None
    assert loaded.payment_id == payment_id
    assert isinstance(loaded.bill_amount, Decimal)
    assert isinstance(loaded.fee_amount, Decimal)
    assert isinstance(loaded.total_amount, Decimal)
    assert loaded.bill_amount == Decimal("350.00")
    assert loaded.fee_amount == Decimal("2.50")
    assert loaded.total_amount == Decimal("352.50")
    assert loaded.created_at.tzinfo is not None
    assert loaded.created_at.astimezone(UTC) == created_at

    repository.record_state_transition(
        db, loaded, to_state=PaymentState.FUNDS_HELD, changed_at=created_at + timedelta(seconds=1)
    )
    repository.record_state_transition(
        db,
        loaded,
        to_state=PaymentState.SENT_TO_BILLER,
        changed_at=created_at + timedelta(seconds=2),
    )
    repository.record_state_transition(
        db,
        loaded,
        to_state=PaymentState.COMPLETED,
        biller_reference=f"EC-PG-{tok}",
        changed_at=created_at + timedelta(seconds=3),
    )
    repository.add_audit_log(
        db,
        actor_id=ids["customer_id"],
        actor_role="SYSTEM",
        action="PAYMENT_CHARGE",
        target_type="PAYMENT",
        target_id=payment_id,
        old_value="SentToBiller",
        new_value="Completed",
        created_at=created_at + timedelta(seconds=3),
    )

    history = repository.get_payment_history(db, payment_id)
    assert [(h.from_state, h.to_state) for h in history] == [
        (None, "Initiated"),
        ("Initiated", "FundsHeld"),
        ("FundsHeld", "SentToBiller"),
        ("SentToBiller", "Completed"),
    ]
    assert all(h.created_at.tzinfo is not None for h in history)

    # Enforce PostgreSQL unique, FK, and CHECK constraints inside SAVEPOINTs.
    with pytest.raises(IntegrityError), db.begin_nested():
        repository.create_payment(
            db,
            reference=f"PL-PGA-{tok}-DUPKEY",
            idempotency_key=f"idem-{tok}-1",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="MTR-PG-1",
            bill_amount=Decimal("10.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("12.50"),
        )

    with pytest.raises(IntegrityError), db.begin_nested():
        repository.create_payment(
            db,
            reference=f"PL-PGA-{tok}-1",
            idempotency_key=f"idem-{tok}-DUPREF",
            customer_id=ids["other_customer_id"],
            wallet_id=ids["other_wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="MTR-PG-2",
            bill_amount=Decimal("10.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("12.50"),
        )

    with pytest.raises(IntegrityError), db.begin_nested():
        repository.create_payment(
            db,
            reference=f"PL-PGA-{tok}-BADAGENT",
            idempotency_key=f"idem-{tok}-BADAGENT",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            agent_id=999999999,
            account_ref="MTR-PG-1",
            bill_amount=Decimal("10.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("12.50"),
        )

    with pytest.raises(IntegrityError), db.begin_nested():
        repository.create_payment(
            db,
            reference=f"PL-PGA-{tok}-NEG",
            idempotency_key=f"idem-{tok}-NEG",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="MTR-PG-1",
            bill_amount=Decimal("-1.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("1.50"),
        )


def test_pg_cairo_business_day_daily_used_and_reconciliation_port(db: Session):
    ids = _seed_pg_prerequisites(db)
    tok = ids["token"]
    cairo_day = date(2026, 12, 15)  # Africa/Cairo UTC+2 -> [2026-12-14 22:00Z, 2026-12-15 22:00Z)

    # 21:59:59 UTC Dec 14 == 23:59:59 Cairo Dec 14 (excluded)
    repository.create_payment(
        db,
        reference=f"PL-PGA-{tok}-PREV",
        idempotency_key=f"day-{tok}-prev",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("999.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("1001.50"),
        state=PaymentState.COMPLETED,
        created_at=datetime(2026, 12, 14, 21, 59, 59, tzinfo=UTC),
    )

    # 22:00:00 UTC Dec 14 == 00:00:00 Cairo Dec 15 (included)
    p_start = repository.create_payment(
        db,
        reference=f"PL-PGA-{tok}-START",
        idempotency_key=f"day-{tok}-start",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        state=PaymentState.COMPLETED,
        created_at=datetime(2026, 12, 14, 22, 0, 0, tzinfo=UTC),
    )

    # Mix of active/completed vs non-counting states mid-day Dec 15
    midday = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    created_by_state: dict[PaymentState, object] = {}
    cases = [
        (PaymentState.FUNDS_HELD, Decimal("200.00")),
        (PaymentState.SENT_TO_BILLER, Decimal("300.00")),
        (PaymentState.UNKNOWN, Decimal("400.00")),
        (PaymentState.INITIATED, Decimal("500.00")),
        (PaymentState.FAILED, Decimal("600.00")),
        (PaymentState.REJECTED, Decimal("700.00")),
        (PaymentState.REFUNDED, Decimal("800.00")),
    ]
    for idx, (state, amount) in enumerate(cases):
        created_by_state[state] = repository.create_payment(
            db,
            reference=f"PL-PGA-{tok}-S{idx}",
            idempotency_key=f"day-{tok}-s{idx}",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="M1",
            bill_amount=amount,
            fee_amount=Decimal("5.00"),
            total_amount=amount + Decimal("5.00"),
            state=state,
            created_at=midday,
        )

    # 21:59:59 UTC Dec 15 == 23:59:59 Cairo Dec 15 (included)
    p_end = repository.create_payment(
        db,
        reference=f"PL-PGA-{tok}-END",
        idempotency_key=f"day-{tok}-end",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("50.25"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("52.75"),
        state=PaymentState.COMPLETED,
        created_at=datetime(2026, 12, 15, 21, 59, 59, tzinfo=UTC),
    )

    # 22:00:00 UTC Dec 15 == 00:00:00 Cairo Dec 16 (excluded)
    repository.create_payment(
        db,
        reference=f"PL-PGA-{tok}-NEXT",
        idempotency_key=f"day-{tok}-next",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="M1",
        bill_amount=Decimal("777.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("779.50"),
        state=PaymentState.COMPLETED,
        created_at=datetime(2026, 12, 15, 22, 0, 0, tzinfo=UTC),
    )

    # 100.00 + 200.00 + 300.00 + 400.00 + 50.25 = 1050.25 (bill_amount only)
    assert repository.get_daily_used(db, ids["customer_id"], cairo_day) == Decimal("1050.25")

    records = PaymentQueryPortAdapter(db).payments_for(ids["biller_id"], cairo_day)
    assert records == [
        PaymentRecord(p_start.payment_id, p_start.reference, Decimal("100.00"), "Completed"),
        PaymentRecord(
            created_by_state[PaymentState.SENT_TO_BILLER].payment_id,
            created_by_state[PaymentState.SENT_TO_BILLER].reference,
            Decimal("300.00"),
            "SentToBiller",
        ),
        PaymentRecord(
            created_by_state[PaymentState.UNKNOWN].payment_id,
            created_by_state[PaymentState.UNKNOWN].reference,
            Decimal("400.00"),
            "Unknown",
        ),
        PaymentRecord(
            created_by_state[PaymentState.FAILED].payment_id,
            created_by_state[PaymentState.FAILED].reference,
            Decimal("600.00"),
            "Failed",
        ),
        PaymentRecord(
            created_by_state[PaymentState.REFUNDED].payment_id,
            created_by_state[PaymentState.REFUNDED].reference,
            Decimal("800.00"),
            "Refunded",
        ),
        PaymentRecord(p_end.payment_id, p_end.reference, Decimal("50.25"), "Completed"),
    ]


def test_pg_temporary_block_on_conflict_and_customer_profile_queries(db: Session):
    ids = _seed_pg_prerequisites(db)
    now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    block_10m = now + timedelta(minutes=10)
    block_5m = now + timedelta(minutes=5)
    block_20m = now + timedelta(minutes=20)

    inserted = repository.set_temporary_block(db, ids["customer_id"], block_10m, updated_at=now)
    assert inserted.blocked_until.astimezone(UTC) == block_10m

    # Shorter block must not overwrite an existing later TIMESTAMPTZ block.
    kept = repository.set_temporary_block(
        db, ids["customer_id"], block_5m, updated_at=now + timedelta(seconds=1)
    )
    assert kept.blocked_until.astimezone(UTC) == block_10m

    # Longer block extends blocked_until.
    extended = repository.set_temporary_block(
        db, ids["customer_id"], block_20m, updated_at=now + timedelta(seconds=2)
    )
    assert extended.blocked_until.astimezone(UTC) == block_20m

    profile = repository.get_customer_fraud_profile(db, ids["customer_id"], for_update=True)
    assert profile is not None
    assert profile.verification_level == "BASIC"
    assert profile.status == "ACTIVE"
    assert profile.blocked_until is not None
    assert profile.blocked_until.tzinfo is not None
    assert profile.blocked_until.astimezone(UTC) == block_20m

    contact = repository.get_customer_wallet_contact(db, ids["customer_id"], for_update=True)
    assert contact == repository.CustomerWalletContact(
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        phone=ids["cust_phone"],
        verification_level="BASIC",
        status="ACTIVE",
    )
    assert repository.get_customer_wallet_contact(db, 999999999, for_update=True) is None

    repository.clear_temporary_block(db, ids["customer_id"], updated_at=now + timedelta(seconds=3))
    assert repository.set_customer_status(db, ids["customer_id"], " blocked ") is True
    assert repository.set_customer_status(db, 999999999, "ACTIVE") is False

    updated = repository.get_customer_fraud_profile(db, ids["customer_id"])
    assert updated is not None
    assert updated.status == "BLOCKED"
    assert updated.blocked_until is None


def test_pg_native_date_promotion_and_zero_commission(db: Session):
    ids = _seed_pg_prerequisites(db, wallet_balance=Decimal("500.00"))
    tok = ids["token"]

    db.execute(
        text(
            "INSERT INTO promotions (biller_id, start_date, end_date, is_active) "
            "VALUES (:b, DATE '2026-12-01', DATE '2026-12-31', true)"
        ),
        {"b": ids["biller_id"]},
    )
    db.flush()

    biller_key = ids["biller_name"].lower()
    adapter = _FakeBillerAdapter(
        inquiry_amount=Decimal("100.00"),
        pay_result=BillerResult(Outcome.CONFIRMED, biller_reference=f"EC-PROMO-{tok}"),
    )
    service = PaymentService(
        biller_factory=_FakeBillerFactory({biller_key: adapter}),
        event_publisher=lambda _: None,
        clock=lambda: datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
        reference_generator=lambda: f"PL-PGA-{tok}-PROMO",
    )

    quote = service.inquire_bill(db, service_id=ids["service_id"], account_ref="MTR-PG-1")
    assert quote.bill_amount == Decimal("100.00")
    assert quote.fee_amount == Decimal("0.00")
    assert quote.total_amount == Decimal("100.00")

    prep = service.prepare_payment(
        db,
        customer_id=ids["customer_id"],
        service_id=ids["service_id"],
        account_ref="MTR-PG-1",
        bill_amount=Decimal("100.00"),
        idempotency_key=f"promo-{tok}",
        agent_id=ids["agent_id"],
    )
    assert prep.needs_biller_call is True
    assert prep.result.fee_amount == Decimal("0.00")
    assert prep.result.total_amount == Decimal("100.00")

    biller_result = service.call_biller(
        biller_code=biller_key,
        reference=prep.result.reference,
        bill_amount=prep.result.bill_amount,
    )
    settled, _ = service.settle_payment(db, prep.result.reference, biller_result)

    assert settled.state == PaymentState.COMPLETED
    assert get_balances(db, ids["wallet_id"]) == (Decimal("400.00"), Decimal("0.00"))
    assert get_balances(db, ids["agent_wallet_id"]) == (Decimal("0.00"), Decimal("0.00"))
    commission_rows = db.execute(
        text(
            "SELECT COUNT(*) FROM ledger_entries "
            "WHERE wallet_id = :w AND entry_type = 'COMMISSION'"
        ),
        {"w": ids["agent_wallet_id"]},
    ).scalar_one()
    assert commission_rows == 0


def test_pg_reserve_or_get_payment_savepoint_keeps_outer_transaction_usable(db: Session):
    ids = _seed_pg_prerequisites(db)
    tok = ids["token"]
    now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

    first, created_first = repository.reserve_or_get_payment(
        db,
        reference=f"PL-PGA-{tok}-R1",
        idempotency_key=f"res-{tok}",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="MTR-PG-1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        created_at=now,
    )
    duplicate, created_second = repository.reserve_or_get_payment(
        db,
        reference=f"PL-PGA-{tok}-R2",
        idempotency_key=f"res-{tok}",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["biller_id"],
        service_id=ids["service_id"],
        account_ref="MTR-PG-1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        created_at=now,
    )

    assert created_first is True
    assert created_second is False
    assert duplicate.payment_id == first.payment_id

    # Outer session must remain healthy after the SAVEPOINT rollback and allow further writes.
    repository.record_state_transition(
        db,
        first,
        to_state=PaymentState.FUNDS_HELD,
        changed_at=now + timedelta(seconds=1),
    )
    repository.add_audit_log(
        db,
        actor_id=ids["customer_id"],
        actor_role="CUSTOMER",
        action="IDEMPOTENT_REPLAY",
        target_type="PAYMENT",
        target_id=first.payment_id,
        created_at=now + timedelta(seconds=1),
    )
    db.flush()

    assert repository.get_payment_by_reference(db, first.reference).state == "FundsHeld"
    logs = repository.list_audit_logs(db, target_type="PAYMENT", target_id=first.payment_id)
    assert [entry.action for entry in logs] == ["IDEMPOTENT_REPLAY"]

    # A different IntegrityError (duplicate reference) must still propagate without poisoning db.
    with pytest.raises(IntegrityError):
        repository.reserve_or_get_payment(
            db,
            reference=f"PL-PGA-{tok}-R1",
            idempotency_key=f"res-{tok}-OTHER",
            customer_id=ids["other_customer_id"],
            wallet_id=ids["other_wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="MTR-PG-2",
            bill_amount=Decimal("50.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("52.50"),
            created_at=now,
        )


def _cleanup_pg_test_records(
    *,
    customer_ids: list[int],
    wallet_ids: list[int],
    biller_ids: list[int],
    service_ids: list[int],
) -> None:
    """Delete only records created by a single committed concurrency test, in FK order."""
    session = SessionLocal()
    try:
        payment_ids: list[int] = []
        if customer_ids:
            payment_stmt = text(
                "SELECT payment_id FROM payments WHERE customer_id IN :cids"
            ).bindparams(sa.bindparam("cids", expanding=True))
            payment_ids = list(session.execute(payment_stmt, {"cids": customer_ids}).scalars().all())

        if payment_ids:
            session.execute(
                text(
                    "DELETE FROM audit_logs "
                    "WHERE target_type = 'PAYMENT' AND target_id IN :pids"
                ).bindparams(sa.bindparam("pids", expanding=True)),
                {"pids": payment_ids},
            )
            session.execute(
                text("DELETE FROM retry_attempts WHERE payment_id IN :pids").bindparams(
                    sa.bindparam("pids", expanding=True)
                ),
                {"pids": payment_ids},
            )
            session.execute(
                text("DELETE FROM payment_state_history WHERE payment_id IN :pids").bindparams(
                    sa.bindparam("pids", expanding=True)
                ),
                {"pids": payment_ids},
            )

        if customer_ids:
            session.execute(
                text(
                    "DELETE FROM audit_logs "
                    "WHERE (target_type = 'CUSTOMER' AND target_id IN :cids) "
                    "OR actor_id IN :cids"
                ).bindparams(sa.bindparam("cids", expanding=True)),
                {"cids": customer_ids},
            )
            session.execute(
                text("DELETE FROM account_blocks WHERE customer_id IN :cids").bindparams(
                    sa.bindparam("cids", expanding=True)
                ),
                {"cids": customer_ids},
            )
            session.execute(
                text("DELETE FROM payments WHERE customer_id IN :cids").bindparams(
                    sa.bindparam("cids", expanding=True)
                ),
                {"cids": customer_ids},
            )

        if wallet_ids:
            session.execute(
                text("DELETE FROM ledger_entries WHERE wallet_id IN :wids").bindparams(
                    sa.bindparam("wids", expanding=True)
                ),
                {"wids": wallet_ids},
            )
            session.execute(
                text("DELETE FROM top_ups WHERE wallet_id IN :wids").bindparams(
                    sa.bindparam("wids", expanding=True)
                ),
                {"wids": wallet_ids},
            )

        if biller_ids:
            session.execute(
                text("DELETE FROM promotions WHERE biller_id IN :bids").bindparams(
                    sa.bindparam("bids", expanding=True)
                ),
                {"bids": biller_ids},
            )

        if service_ids:
            session.execute(
                text("DELETE FROM fee_rules WHERE service_id IN :sids").bindparams(
                    sa.bindparam("sids", expanding=True)
                ),
                {"sids": service_ids},
            )
            session.execute(
                text("DELETE FROM service_input_fields WHERE service_id IN :sids").bindparams(
                    sa.bindparam("sids", expanding=True)
                ),
                {"sids": service_ids},
            )
            session.execute(
                text("DELETE FROM services WHERE service_id IN :sids").bindparams(
                    sa.bindparam("sids", expanding=True)
                ),
                {"sids": service_ids},
            )

        if biller_ids:
            session.execute(
                text("DELETE FROM billers WHERE biller_id IN :bids").bindparams(
                    sa.bindparam("bids", expanding=True)
                ),
                {"bids": biller_ids},
            )

        if wallet_ids:
            session.execute(
                text("DELETE FROM wallets WHERE wallet_id IN :wids").bindparams(
                    sa.bindparam("wids", expanding=True)
                ),
                {"wids": wallet_ids},
            )

        if customer_ids:
            session.execute(
                text("DELETE FROM customers WHERE customer_id IN :cids").bindparams(
                    sa.bindparam("cids", expanding=True)
                ),
                {"cids": customer_ids},
            )

        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def test_pg_concurrent_prepare_payment_same_idempotency_key_creates_one_payment_and_one_hold():
    setup = SessionLocal()
    customer_ids: list[int] = []
    wallet_ids: list[int] = []
    biller_ids: list[int] = []
    service_ids: list[int] = []
    try:
        ids = _seed_pg_prerequisites(setup, wallet_balance=Decimal("500.00"))
        setup.commit()
        customer_ids = [ids["customer_id"], ids["other_customer_id"], ids["agent_id"]]
        wallet_ids = [ids["wallet_id"], ids["other_wallet_id"], ids["agent_wallet_id"]]
        biller_ids = [ids["biller_id"]]
        service_ids = [ids["service_id"]]

        tok = ids["token"]
        biller_key = ids["biller_name"].lower()
        shared_key = f"pg-conc-idem-{tok}"
        account_ref = f"MTR-CONC-{tok}"
        bill_amount = Decimal("100.00")

        service = PaymentService(
            biller_factory=_FakeBillerFactory({biller_key: _FakeBillerAdapter()}),
            event_publisher=lambda _: None,
            clock=lambda: datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
            reference_generator=lambda: f"PL-PGB-{tok}-{uuid.uuid4().hex[:6].upper()}",
        )

        barrier = threading.Barrier(2, timeout=5)
        results = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def worker() -> None:
            session = SessionLocal()
            committed = False
            try:
                barrier.wait(timeout=5)
                prepared = service.prepare_payment(
                    session,
                    customer_id=ids["customer_id"],
                    service_id=ids["service_id"],
                    account_ref=account_ref,
                    bill_amount=bill_amount,
                    idempotency_key=shared_key,
                )
                session.commit()
                committed = True
                with lock:
                    results.append(prepared)
            except (SQLAlchemyError, PaymentError, threading.BrokenBarrierError) as exc:
                with lock:
                    errors.append(exc)
            except Exception as exc:
                with lock:
                    errors.append(exc)
                raise
            finally:
                if not committed:
                    session.rollback()
                session.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive(), "Worker thread timed out"

        assert errors == []
        assert len(results) == 2

        first_res, second_res = results
        assert first_res.result.payment_id == second_res.result.payment_id
        assert first_res.result.reference == second_res.result.reference
        assert first_res.result.state == PaymentState.SENT_TO_BILLER
        assert second_res.result.state == PaymentState.SENT_TO_BILLER
        assert first_res.result.bill_amount == Decimal("100.00")
        assert second_res.result.bill_amount == Decimal("100.00")
        assert first_res.result.fee_amount == Decimal("2.50")
        assert second_res.result.fee_amount == Decimal("2.50")
        assert first_res.result.total_amount == Decimal("102.50")
        assert second_res.result.total_amount == Decimal("102.50")
        assert sorted((r.result.replayed, r.needs_biller_call) for r in results) == [
            (False, True),
            (True, False),
        ]

        verify = SessionLocal()
        try:
            payment_count = verify.execute(
                text(
                    "SELECT COUNT(*) FROM payments "
                    "WHERE customer_id = :c AND idempotency_key = :k"
                ),
                {"c": ids["customer_id"], "k": shared_key},
            ).scalar_one()
            hold_count = verify.execute(
                text(
                    "SELECT COUNT(*) FROM ledger_entries "
                    "WHERE wallet_id = :w AND entry_type = 'HOLD' "
                    "AND reference_type = 'PAYMENT' AND reference_id = :pid"
                ),
                {"w": ids["wallet_id"], "pid": first_res.result.payment_id},
            ).scalar_one()
            available, held = get_balances(verify, ids["wallet_id"])

            assert payment_count == 1
            assert hold_count == 1
            assert (available, held) == (Decimal("397.50"), Decimal("102.50"))
        finally:
            verify.close()
    finally:
        setup.close()
        _cleanup_pg_test_records(
            customer_ids=customer_ids,
            wallet_ids=wallet_ids,
            biller_ids=biller_ids,
            service_ids=service_ids,
        )


def test_pg_concurrent_prepare_payment_same_key_conflicting_payload_returns_conflict():
    setup = SessionLocal()
    customer_ids: list[int] = []
    wallet_ids: list[int] = []
    biller_ids: list[int] = []
    service_ids: list[int] = []
    try:
        ids = _seed_pg_prerequisites(setup, wallet_balance=Decimal("500.00"))
        setup.commit()
        customer_ids = [ids["customer_id"], ids["other_customer_id"], ids["agent_id"]]
        wallet_ids = [ids["wallet_id"], ids["other_wallet_id"], ids["agent_wallet_id"]]
        biller_ids = [ids["biller_id"]]
        service_ids = [ids["service_id"]]

        tok = ids["token"]
        biller_key = ids["biller_name"].lower()
        shared_key = f"pg-conc-conflict-{tok}"
        account_ref = f"MTR-CONFLICT-{tok}"

        service = PaymentService(
            biller_factory=_FakeBillerFactory({biller_key: _FakeBillerAdapter()}),
            event_publisher=lambda _: None,
            clock=lambda: datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
            reference_generator=lambda: f"PL-PGB-{tok}-{uuid.uuid4().hex[:6].upper()}",
        )

        barrier = threading.Barrier(2, timeout=5)
        successes = []
        conflicts: list[tuple[Decimal, IdempotencyConflictError]] = []
        unexpected_errors: list[Exception] = []
        lock = threading.Lock()

        def worker(amount: Decimal) -> None:
            session = SessionLocal()
            committed = False
            try:
                barrier.wait(timeout=5)
                prepared = service.prepare_payment(
                    session,
                    customer_id=ids["customer_id"],
                    service_id=ids["service_id"],
                    account_ref=account_ref,
                    bill_amount=amount,
                    idempotency_key=shared_key,
                )
                session.commit()
                committed = True
                with lock:
                    successes.append((amount, prepared))
            except IdempotencyConflictError as exc:
                session.rollback()
                with lock:
                    conflicts.append((amount, exc))
            except (SQLAlchemyError, PaymentError, threading.BrokenBarrierError) as exc:
                with lock:
                    unexpected_errors.append(exc)
            except Exception as exc:
                with lock:
                    unexpected_errors.append(exc)
                raise
            finally:
                if not committed:
                    session.rollback()
                session.close()

        threads = [
            threading.Thread(target=worker, args=(Decimal("100.00"),)),
            threading.Thread(target=worker, args=(Decimal("200.00"),)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive(), "Worker thread timed out"

        assert unexpected_errors == []
        assert len(successes) == 1
        assert len(conflicts) == 1

        winner_amount, winner_prep = successes[0]
        loser_amount, conflict_exc = conflicts[0]
        assert isinstance(conflict_exc, IdempotencyConflictError)
        assert {winner_amount, loser_amount} == {Decimal("100.00"), Decimal("200.00")}

        expected_fee = Decimal("2.50")
        expected_total = winner_amount + expected_fee
        assert winner_prep.result.bill_amount == winner_amount
        assert winner_prep.result.fee_amount == expected_fee
        assert winner_prep.result.total_amount == expected_total
        assert winner_prep.result.state == PaymentState.SENT_TO_BILLER
        assert winner_prep.result.replayed is False
        assert winner_prep.needs_biller_call is True

        verify = SessionLocal()
        try:
            persisted_rows = verify.execute(
                text(
                    "SELECT payment_id, bill_amount, fee_amount, total_amount, state "
                    "FROM payments WHERE customer_id = :c AND idempotency_key = :k"
                ),
                {"c": ids["customer_id"], "k": shared_key},
            ).all()
            assert len(persisted_rows) == 1
            persisted = persisted_rows[0]
            assert persisted.payment_id == winner_prep.result.payment_id
            assert persisted.bill_amount == winner_amount
            assert persisted.fee_amount == expected_fee
            assert persisted.total_amount == expected_total
            assert persisted.state == PaymentState.SENT_TO_BILLER.value

            hold_count = verify.execute(
                text(
                    "SELECT COUNT(*) FROM ledger_entries "
                    "WHERE wallet_id = :w AND entry_type = 'HOLD' "
                    "AND reference_type = 'PAYMENT' AND reference_id = :pid"
                ),
                {"w": ids["wallet_id"], "pid": persisted.payment_id},
            ).scalar_one()
            assert hold_count == 1

            available, held = get_balances(verify, ids["wallet_id"])
            assert (available, held) == (Decimal("500.00") - expected_total, expected_total)
        finally:
            verify.close()
    finally:
        setup.close()
        _cleanup_pg_test_records(
            customer_ids=customer_ids,
            wallet_ids=wallet_ids,
            biller_ids=biller_ids,
            service_ids=service_ids,
        )


def test_pg_concurrent_reserve_or_get_payment_savepoint_race():
    setup = SessionLocal()
    customer_ids: list[int] = []
    wallet_ids: list[int] = []
    biller_ids: list[int] = []
    service_ids: list[int] = []
    try:
        ids = _seed_pg_prerequisites(setup, wallet_balance=Decimal("500.00"))
        setup.commit()
        customer_ids = [ids["customer_id"], ids["other_customer_id"], ids["agent_id"]]
        wallet_ids = [ids["wallet_id"], ids["other_wallet_id"], ids["agent_wallet_id"]]
        biller_ids = [ids["biller_id"]]
        service_ids = [ids["service_id"]]

        tok = ids["token"]
        shared_key = f"pg-sp-race-{tok}"
        ref_a = f"PL-PGB-{tok}-SPA"
        ref_b = f"PL-PGB-{tok}-SPB"
        now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        barrier = threading.Barrier(2, timeout=5)
        outcomes: list[tuple[int, str, bool]] = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def worker(reference: str) -> None:
            session = SessionLocal()
            committed = False
            try:
                barrier.wait(timeout=5)
                payment, created = repository.reserve_or_get_payment(
                    session,
                    reference=reference,
                    idempotency_key=shared_key,
                    customer_id=ids["customer_id"],
                    wallet_id=ids["wallet_id"],
                    biller_id=ids["biller_id"],
                    service_id=ids["service_id"],
                    account_ref=f"MTR-SP-{tok}",
                    bill_amount=Decimal("100.00"),
                    fee_amount=Decimal("2.50"),
                    total_amount=Decimal("102.50"),
                    created_at=now,
                )
                if not created:
                    repository.add_audit_log(
                        session,
                        actor_id=ids["customer_id"],
                        actor_role="CUSTOMER",
                        action="PG_SAVEPOINT_REPLAY",
                        target_type="PAYMENT",
                        target_id=payment.payment_id,
                        created_at=now,
                    )
                outcome = (payment.payment_id, payment.reference, created)
                session.commit()
                committed = True
                with lock:
                    outcomes.append(outcome)
            except (SQLAlchemyError, PaymentError, threading.BrokenBarrierError) as exc:
                with lock:
                    errors.append(exc)
            except Exception as exc:
                with lock:
                    errors.append(exc)
                raise
            finally:
                if not committed:
                    session.rollback()
                session.close()

        threads = [
            threading.Thread(target=worker, args=(ref_a,)),
            threading.Thread(target=worker, args=(ref_b,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive(), "Worker thread timed out"

        assert errors == []
        assert len(outcomes) == 2

        pid_1, persisted_ref_1, created_1 = outcomes[0]
        pid_2, persisted_ref_2, created_2 = outcomes[1]
        assert pid_1 == pid_2
        assert persisted_ref_1 == persisted_ref_2
        assert persisted_ref_1 in {ref_a, ref_b}
        assert sorted([created_1, created_2]) == [False, True]

        verify = SessionLocal()
        try:
            persisted_rows = verify.execute(
                text(
                    "SELECT payment_id, reference FROM payments "
                    "WHERE customer_id = :c AND idempotency_key = :k"
                ),
                {"c": ids["customer_id"], "k": shared_key},
            ).all()
            assert len(persisted_rows) == 1
            assert persisted_rows[0].payment_id == pid_1
            assert persisted_rows[0].reference == persisted_ref_1

            replay_logs = repository.list_audit_logs(
                verify, target_type="PAYMENT", target_id=pid_1
            )
            assert [entry.action for entry in replay_logs] == ["PG_SAVEPOINT_REPLAY"]
        finally:
            verify.close()
    finally:
        setup.close()
        _cleanup_pg_test_records(
            customer_ids=customer_ids,
            wallet_ids=wallet_ids,
            biller_ids=biller_ids,
            service_ids=service_ids,
        )


def test_pg_concurrent_prepare_payment_prevents_wallet_overspend():
    setup = SessionLocal()
    customer_ids: list[int] = []
    wallet_ids: list[int] = []
    biller_ids: list[int] = []
    service_ids: list[int] = []
    try:
        ids = _seed_pg_prerequisites(setup, wallet_balance=Decimal("150.00"))
        setup.commit()
        customer_ids = [ids["customer_id"], ids["other_customer_id"], ids["agent_id"]]
        wallet_ids = [ids["wallet_id"], ids["other_wallet_id"], ids["agent_wallet_id"]]
        biller_ids = [ids["biller_id"]]
        service_ids = [ids["service_id"]]

        tok = ids["token"]
        biller_key = ids["biller_name"].lower()
        account_ref = f"MTR-OVER-{tok}"
        idem_a = f"pg-over-a-{tok}"
        idem_b = f"pg-over-b-{tok}"

        service = PaymentService(
            biller_factory=_FakeBillerFactory({biller_key: _FakeBillerAdapter()}),
            event_publisher=lambda _: None,
            clock=lambda: datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
            reference_generator=lambda: f"PL-PGB-{tok}-{uuid.uuid4().hex[:6].upper()}",
        )

        barrier = threading.Barrier(2, timeout=5)
        results = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def worker(idempotency_key: str) -> None:
            session = SessionLocal()
            committed = False
            try:
                barrier.wait(timeout=5)
                prepared = service.prepare_payment(
                    session,
                    customer_id=ids["customer_id"],
                    service_id=ids["service_id"],
                    account_ref=account_ref,
                    bill_amount=Decimal("100.00"),
                    idempotency_key=idempotency_key,
                )
                session.commit()
                committed = True
                with lock:
                    results.append(prepared)
            except (SQLAlchemyError, PaymentError, threading.BrokenBarrierError) as exc:
                with lock:
                    errors.append(exc)
            except Exception as exc:
                with lock:
                    errors.append(exc)
                raise
            finally:
                if not committed:
                    session.rollback()
                session.close()

        threads = [
            threading.Thread(target=worker, args=(idem_a,)),
            threading.Thread(target=worker, args=(idem_b,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive(), "Worker thread timed out"

        assert errors == []
        assert len(results) == 2

        sent_results = [r for r in results if r.result.state == PaymentState.SENT_TO_BILLER]
        rejected_results = [r for r in results if r.result.state == PaymentState.REJECTED]
        assert len(sent_results) == 1
        assert len(rejected_results) == 1

        winner = sent_results[0]
        loser = rejected_results[0]
        assert winner.needs_biller_call is True
        assert winner.result.total_amount == Decimal("102.50")
        assert winner.event is None

        assert loser.needs_biller_call is False
        assert loser.result.reason == "Insufficient wallet balance"
        assert loser.event is not None
        assert loser.event["event_type"] == "payment.failed"
        assert loser.event["reason"] == "Insufficient wallet balance"

        verify = SessionLocal()
        try:
            payment_rows = verify.execute(
                text(
                    "SELECT payment_id, state, total_amount FROM payments "
                    "WHERE customer_id = :c ORDER BY payment_id"
                ),
                {"c": ids["customer_id"]},
            ).all()
            assert len(payment_rows) == 2
            assert {row.state for row in payment_rows} == {"SentToBiller", "Rejected"}

            hold_rows = verify.execute(
                text(
                    "SELECT reference_type, reference_id, amount FROM ledger_entries "
                    "WHERE wallet_id = :w AND entry_type = 'HOLD'"
                ),
                {"w": ids["wallet_id"]},
            ).all()
            assert len(hold_rows) == 1
            assert hold_rows[0].reference_type == "PAYMENT"
            assert hold_rows[0].reference_id == winner.result.payment_id
            assert hold_rows[0].amount == Decimal("102.50")

            loser_holds = verify.execute(
                text(
                    "SELECT COUNT(*) FROM ledger_entries "
                    "WHERE wallet_id = :w AND entry_type = 'HOLD' "
                    "AND reference_type = 'PAYMENT' AND reference_id = :pid"
                ),
                {"w": ids["wallet_id"], "pid": loser.result.payment_id},
            ).scalar_one()
            assert loser_holds == 0

            available, held = get_balances(verify, ids["wallet_id"])
            assert available >= Decimal("0.00")
            assert (available, held) == (Decimal("47.50"), Decimal("102.50"))

            winner_history = repository.get_payment_history(verify, winner.result.payment_id)
            assert [(h.from_state, h.to_state) for h in winner_history] == [
                (None, "Initiated"),
                ("Initiated", "FundsHeld"),
                ("FundsHeld", "SentToBiller"),
            ]

            loser_history = repository.get_payment_history(verify, loser.result.payment_id)
            assert [(h.from_state, h.to_state) for h in loser_history] == [
                (None, "Initiated"),
                ("Initiated", "Rejected"),
            ]
        finally:
            verify.close()
    finally:
        setup.close()
        _cleanup_pg_test_records(
            customer_ids=customer_ids,
            wallet_ids=wallet_ids,
            biller_ids=biller_ids,
            service_ids=service_ids,
        )


def test_pg_concurrent_duplicate_confirmed_callbacks_settle_once():
    setup = SessionLocal()
    customer_ids: list[int] = []
    wallet_ids: list[int] = []
    biller_ids: list[int] = []
    service_ids: list[int] = []
    try:
        ids = _seed_pg_prerequisites(setup, wallet_balance=Decimal("500.00"))
        customer_ids = [ids["customer_id"], ids["other_customer_id"], ids["agent_id"]]
        wallet_ids = [ids["wallet_id"], ids["other_wallet_id"], ids["agent_wallet_id"]]
        biller_ids = [ids["biller_id"]]
        service_ids = [ids["service_id"]]

        tok = ids["token"]
        biller_key = ids["biller_name"].lower()
        published_events: list[dict] = []
        event_lock = threading.Lock()

        def _publish(event: dict) -> None:
            with event_lock:
                published_events.append(event)

        service = PaymentService(
            biller_factory=_FakeBillerFactory({biller_key: _FakeBillerAdapter()}),
            event_publisher=_publish,
            clock=lambda: datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
            reference_generator=lambda: f"PL-PGB-{tok}-{uuid.uuid4().hex[:6].upper()}",
        )

        prep = service.prepare_payment(
            setup,
            customer_id=ids["customer_id"],
            service_id=ids["service_id"],
            account_ref=f"MTR-DUPCB-{tok}",
            bill_amount=Decimal("100.00"),
            idempotency_key=f"dup-cb-{tok}",
            agent_id=ids["agent_id"],
        )
        setup.commit()
        assert prep.result.state == PaymentState.SENT_TO_BILLER
        assert prep.result.fee_amount == Decimal("2.50")
        assert prep.result.total_amount == Decimal("102.50")

        biller_ref = f"EC-DUP-{tok}"
        barrier = threading.Barrier(2, timeout=5)
        worker_states: list[str] = []
        errors: list[Exception] = []
        state_lock = threading.Lock()

        def worker() -> None:
            session = SessionLocal()
            committed = False
            try:
                port = PaymentOutcomePortAdapter(session, service)
                barrier.wait(timeout=5)
                port.report_outcome(
                    prep.result.reference,
                    BillerResult(Outcome.CONFIRMED, biller_reference=biller_ref),
                )
                session.commit()
                committed = True
                payment_row = repository.get_payment_by_reference(session, prep.result.reference)
                assert payment_row is not None
                with state_lock:
                    worker_states.append(payment_row.state)
            except (SQLAlchemyError, PaymentError, threading.BrokenBarrierError) as exc:
                with state_lock:
                    errors.append(exc)
            except Exception as exc:
                with state_lock:
                    errors.append(exc)
                raise
            finally:
                if not committed:
                    session.rollback()
                session.close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive(), "Worker thread timed out"

        assert errors == []
        assert worker_states == ["Completed", "Completed"]

        expected_commission = calculate_commission(prep.result.fee_amount)
        assert expected_commission == Decimal("1.00")

        verify = SessionLocal()
        try:
            final_payment = repository.get_payment_by_reference(verify, prep.result.reference)
            assert final_payment is not None
            assert final_payment.state == PaymentState.COMPLETED.value
            assert final_payment.biller_reference == biller_ref

            assert get_balances(verify, ids["wallet_id"]) == (Decimal("397.50"), Decimal("0.00"))
            assert get_balances(verify, ids["agent_wallet_id"]) == (
                expected_commission,
                Decimal("0.00"),
            )

            ledger_counts = verify.execute(
                text(
                    "SELECT entry_type, COUNT(*) AS cnt FROM ledger_entries "
                    "WHERE reference_type = 'PAYMENT' AND reference_id = :pid "
                    "GROUP BY entry_type"
                ),
                {"pid": prep.result.payment_id},
            ).all()
            assert {row.entry_type: row.cnt for row in ledger_counts} == {
                "HOLD": 1,
                "CHARGE": 1,
                "COMMISSION": 1,
            }

            history = repository.get_payment_history(verify, prep.result.payment_id)
            assert [(h.from_state, h.to_state) for h in history] == [
                (None, "Initiated"),
                ("Initiated", "FundsHeld"),
                ("FundsHeld", "SentToBiller"),
                ("SentToBiller", "Completed"),
            ]
            assert sum(
                1
                for h in history
                if h.from_state == "SentToBiller" and h.to_state == "Completed"
            ) == 1

            charge_audits = verify.execute(
                text(
                    "SELECT COUNT(*) FROM audit_logs "
                    "WHERE target_type = 'PAYMENT' AND target_id = :pid "
                    "AND action = 'PAYMENT_CHARGE'"
                ),
                {"pid": prep.result.payment_id},
            ).scalar_one()
            assert charge_audits == 1

            assert len(published_events) == 1
            assert published_events[0]["event_type"] == "payment.completed"
            assert published_events[0]["reference"] == prep.result.reference
        finally:
            verify.close()
    finally:
        setup.close()
        _cleanup_pg_test_records(
            customer_ids=customer_ids,
            wallet_ids=wallet_ids,
            biller_ids=biller_ids,
            service_ids=service_ids,
        )


def test_pg_concurrent_recover_stale_sent_payments_skip_locked():
    setup = SessionLocal()
    locker: Session | None = None
    customer_ids: list[int] = []
    wallet_ids: list[int] = []
    biller_ids: list[int] = []
    service_ids: list[int] = []
    try:
        ids = _seed_pg_prerequisites(setup, wallet_balance=Decimal("1000.00"))
        customer_ids = [ids["customer_id"], ids["other_customer_id"], ids["agent_id"]]
        wallet_ids = [ids["wallet_id"], ids["other_wallet_id"], ids["agent_wallet_id"]]
        biller_ids = [ids["biller_id"]]
        service_ids = [ids["service_id"]]

        tok = ids["token"]
        biller_key = ids["biller_name"].lower()
        stale_at = datetime(2026, 12, 15, 11, 50, tzinfo=UTC)
        cutoff = datetime(2026, 12, 15, 11, 55, tzinfo=UTC)
        fresh_at = datetime(2026, 12, 15, 11, 59, 30, tzinfo=UTC)
        recovery_now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        stale_payments = []
        for idx in range(1, 5):
            p = repository.create_payment(
                setup,
                reference=f"PL-PGB-{tok}-STALE{idx}",
                idempotency_key=f"stale-{tok}-{idx}",
                customer_id=ids["customer_id"],
                wallet_id=ids["wallet_id"],
                biller_id=ids["biller_id"],
                service_id=ids["service_id"],
                account_ref=f"MTR-STALE-{idx}",
                bill_amount=Decimal("100.00"),
                fee_amount=Decimal("2.50"),
                total_amount=Decimal("102.50"),
                state=PaymentState.SENT_TO_BILLER,
                created_at=stale_at,
            )
            hold_funds(setup, ids["wallet_id"], Decimal("102.50"), "PAYMENT", p.payment_id)
            stale_payments.append(p)

        fresh_payment = repository.create_payment(
            setup,
            reference=f"PL-PGB-{tok}-FRESH",
            idempotency_key=f"fresh-{tok}",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref="MTR-FRESH",
            bill_amount=Decimal("100.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("102.50"),
            state=PaymentState.SENT_TO_BILLER,
            created_at=fresh_at,
        )
        hold_funds(setup, ids["wallet_id"], Decimal("102.50"), "PAYMENT", fresh_payment.payment_id)
        setup.commit()

        p1, p2, p3, p4 = stale_payments
        stale_ids = [p.payment_id for p in stale_payments]
        all_payment_ids = [*stale_ids, fresh_payment.payment_id]

        scheduled_by_worker: dict[str, list[int]] = {"worker_a": [], "worker_b": []}
        scheduler_lock = threading.Lock()

        def _make_worker_service(worker_name: str) -> PaymentService:
            def _track_retries(
                db_sess: Session,
                payment_id: int,
                reference: str,
                biller_code: str,
                now: datetime,
            ) -> None:
                with scheduler_lock:
                    scheduled_by_worker[worker_name].append(payment_id)
                schedule_retries(db_sess, payment_id, reference, biller_code, now)

            return PaymentService(
                biller_factory=_FakeBillerFactory({biller_key: _FakeBillerAdapter()}),
                event_publisher=lambda _: None,
                retry_scheduler=_track_retries,
                clock=lambda: recovery_now,
            )

        # Hold uncommitted FOR UPDATE locks on p1 and p2 while Worker A recovers unlocked rows.
        locker = SessionLocal()
        locked_1 = repository.get_payment_by_reference(locker, p1.reference, for_update=True)
        locked_2 = repository.get_payment_by_reference(locker, p2.reference, for_update=True)
        assert locked_1 is not None and locked_2 is not None

        worker_a_out: dict[str, object] = {}
        worker_a_errors: list[Exception] = []

        def run_worker(
            worker_service: PaymentService,
            out: dict[str, object],
            err_list: list[Exception],
        ) -> None:
            session = SessionLocal()
            committed = False
            try:
                results, events = worker_service.recover_stale_sent_payments(
                    session, stale_before=cutoff
                )
                session.commit()
                committed = True
                out["results"] = results
                out["events"] = events
            except (SQLAlchemyError, PaymentError) as exc:
                err_list.append(exc)
            except Exception as exc:
                err_list.append(exc)
                raise
            finally:
                if not committed:
                    session.rollback()
                session.close()

        thread_a = threading.Thread(
            target=run_worker,
            args=(_make_worker_service("worker_a"), worker_a_out, worker_a_errors),
        )
        thread_a.start()
        thread_a.join(timeout=5)
        assert not thread_a.is_alive(), "Worker A blocked instead of skipping locked rows"
        assert worker_a_errors == []

        claimed_a = [r.payment_id for r in worker_a_out["results"]]
        events_a = worker_a_out["events"]
        assert claimed_a == [p3.payment_id, p4.payment_id]

        # Release p1 and p2, then run Worker B to recover the remaining two stale rows.
        locker.commit()
        locker.close()
        locker = None

        worker_b_out: dict[str, object] = {}
        worker_b_errors: list[Exception] = []
        thread_b = threading.Thread(
            target=run_worker,
            args=(_make_worker_service("worker_b"), worker_b_out, worker_b_errors),
        )
        thread_b.start()
        thread_b.join(timeout=5)
        assert not thread_b.is_alive(), "Worker B timed out"
        assert worker_b_errors == []

        claimed_b = [r.payment_id for r in worker_b_out["results"]]
        events_b = worker_b_out["events"]
        assert claimed_b == [p1.payment_id, p2.payment_id]

        assert set(claimed_a).isdisjoint(set(claimed_b))
        assert set(claimed_a) | set(claimed_b) == set(stale_ids)

        assert sum(len(pids) for pids in scheduled_by_worker.values()) == 4
        assert scheduled_by_worker["worker_a"] == [p3.payment_id, p4.payment_id]
        assert scheduled_by_worker["worker_b"] == [p1.payment_id, p2.payment_id]

        all_events = [*events_a, *events_b]
        assert len(all_events) == 4
        assert all(ev["event_type"] == "payment.unknown" for ev in all_events)

        verify = SessionLocal()
        try:
            for stale_p in stale_payments:
                row = repository.get_payment_by_id(verify, stale_p.payment_id)
                assert row is not None
                assert row.state == PaymentState.UNKNOWN.value

                retry_count = verify.execute(
                    text("SELECT COUNT(*) FROM retry_attempts WHERE payment_id = :pid"),
                    {"pid": stale_p.payment_id},
                ).scalar_one()
                assert retry_count == 3

                history = repository.get_payment_history(verify, stale_p.payment_id)
                assert [(h.from_state, h.to_state) for h in history] == [
                    (None, "SentToBiller"),
                    ("SentToBiller", "Unknown"),
                ]

            fresh_row = repository.get_payment_by_id(verify, fresh_payment.payment_id)
            assert fresh_row is not None
            assert fresh_row.state == PaymentState.SENT_TO_BILLER.value
            fresh_retries = verify.execute(
                text("SELECT COUNT(*) FROM retry_attempts WHERE payment_id = :pid"),
                {"pid": fresh_payment.payment_id},
            ).scalar_one()
            assert fresh_retries == 0

            release_or_charge_count = verify.execute(
                text(
                    "SELECT COUNT(*) FROM ledger_entries "
                    "WHERE reference_type = 'PAYMENT' AND reference_id IN :pids "
                    "AND entry_type IN ('RELEASE', 'CHARGE')"
                ).bindparams(sa.bindparam("pids", expanding=True)),
                {"pids": all_payment_ids},
            ).scalar_one()
            assert release_or_charge_count == 0

            hold_count = verify.execute(
                text(
                    "SELECT COUNT(*) FROM ledger_entries "
                    "WHERE reference_type = 'PAYMENT' AND reference_id IN :pids "
                    "AND entry_type = 'HOLD'"
                ).bindparams(sa.bindparam("pids", expanding=True)),
                {"pids": all_payment_ids},
            ).scalar_one()
            assert hold_count == 5

            assert get_balances(verify, ids["wallet_id"]) == (Decimal("487.50"), Decimal("512.50"))
        finally:
            verify.close()
    finally:
        if locker is not None:
            locker.rollback()
            locker.close()
        setup.close()
        _cleanup_pg_test_records(
            customer_ids=customer_ids,
            wallet_ids=wallet_ids,
            biller_ids=biller_ids,
            service_ids=service_ids,
        )


def test_pg_outcome_port_event_publishes_once_after_commit():
    setup = SessionLocal()
    customer_ids: list[int] = []
    wallet_ids: list[int] = []
    biller_ids: list[int] = []
    service_ids: list[int] = []
    try:
        ids = _seed_pg_prerequisites(setup, wallet_balance=Decimal("500.00"))
        customer_ids = [ids["customer_id"], ids["other_customer_id"], ids["agent_id"]]
        wallet_ids = [ids["wallet_id"], ids["other_wallet_id"], ids["agent_wallet_id"]]
        biller_ids = [ids["biller_id"]]
        service_ids = [ids["service_id"]]

        tok = ids["token"]
        biller_key = ids["biller_name"].lower()
        published_events: list[dict] = []

        service = PaymentService(
            biller_factory=_FakeBillerFactory({biller_key: _FakeBillerAdapter()}),
            event_publisher=published_events.append,
            clock=lambda: datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
            reference_generator=lambda: f"PL-PGB-{tok}-{uuid.uuid4().hex[:6].upper()}",
        )

        prep_ok = service.prepare_payment(
            setup,
            customer_id=ids["customer_id"],
            service_id=ids["service_id"],
            account_ref=f"MTR-HOOK-{tok}",
            bill_amount=Decimal("100.00"),
            idempotency_key=f"hook-ok-{tok}",
            agent_id=ids["agent_id"],
        )
        prep_fail_pub = service.prepare_payment(
            setup,
            customer_id=ids["customer_id"],
            service_id=ids["service_id"],
            account_ref=f"MTR-HOOK-{tok}",
            bill_amount=Decimal("100.00"),
            idempotency_key=f"hook-failpub-{tok}",
            agent_id=ids["agent_id"],
        )
        setup.commit()
        assert prep_ok.result.state == PaymentState.SENT_TO_BILLER
        assert prep_fail_pub.result.state == PaymentState.SENT_TO_BILLER

        cb_session = SessionLocal()
        try:
            PaymentOutcomePortAdapter(cb_session, service).report_outcome(
                prep_ok.result.reference,
                BillerResult(Outcome.CONFIRMED, biller_reference=f"EC-HOOK-{tok}"),
            )
            assert published_events == []
            assert len(cb_session.info.get(_PENDING_EVENTS_KEY, [])) == 1

            cb_session.commit()
            assert len(published_events) == 1
            assert published_events[0]["event_type"] == "payment.completed"
            assert published_events[0]["reference"] == prep_ok.result.reference
            assert _PENDING_EVENTS_KEY not in cb_session.info

            # Second commit on the same session must not re-publish.
            cb_session.commit()
            assert len(published_events) == 1
        except Exception:
            cb_session.rollback()
            raise
        finally:
            cb_session.close()

        # Publisher exception after commit must be caught by publish_event_safely
        # without rolling back the committed Completed payment or ledger mutations.
        publisher_attempts: list[str] = []

        def _failing_publisher(event: dict) -> None:
            publisher_attempts.append(event["reference"])
            raise RuntimeError("RabbitMQ unavailable")

        failing_service = PaymentService(
            biller_factory=_FakeBillerFactory({biller_key: _FakeBillerAdapter()}),
            event_publisher=_failing_publisher,
            clock=lambda: datetime(2026, 12, 15, 12, 1, tzinfo=UTC),
        )
        fail_session = SessionLocal()
        try:
            PaymentOutcomePortAdapter(fail_session, failing_service).report_outcome(
                prep_fail_pub.result.reference,
                BillerResult(Outcome.CONFIRMED, biller_reference=f"EC-FAILPUB-{tok}"),
            )
            fail_session.commit()
            assert _PENDING_EVENTS_KEY not in fail_session.info
            assert publisher_attempts == [prep_fail_pub.result.reference]
        except Exception:
            fail_session.rollback()
            raise
        finally:
            fail_session.close()

        verify = SessionLocal()
        try:
            p2 = repository.get_payment_by_reference(verify, prep_fail_pub.result.reference)
            assert p2 is not None
            assert p2.state == PaymentState.COMPLETED.value
            assert get_balances(verify, ids["wallet_id"]) == (Decimal("295.00"), Decimal("0.00"))
            assert get_balances(verify, ids["agent_wallet_id"]) == (
                Decimal("2.00"),
                Decimal("0.00"),
            )
        finally:
            verify.close()
    finally:
        setup.close()
        _cleanup_pg_test_records(
            customer_ids=customer_ids,
            wallet_ids=wallet_ids,
            biller_ids=biller_ids,
            service_ids=service_ids,
        )


def test_pg_outcome_port_rollback_discards_events_and_reverts_db():
    setup = SessionLocal()
    customer_ids: list[int] = []
    wallet_ids: list[int] = []
    biller_ids: list[int] = []
    service_ids: list[int] = []
    try:
        ids = _seed_pg_prerequisites(setup, wallet_balance=Decimal("500.00"))
        customer_ids = [ids["customer_id"], ids["other_customer_id"], ids["agent_id"]]
        wallet_ids = [ids["wallet_id"], ids["other_wallet_id"], ids["agent_wallet_id"]]
        biller_ids = [ids["biller_id"]]
        service_ids = [ids["service_id"]]

        tok = ids["token"]
        biller_key = ids["biller_name"].lower()
        published_events: list[dict] = []

        service = PaymentService(
            biller_factory=_FakeBillerFactory({biller_key: _FakeBillerAdapter()}),
            event_publisher=published_events.append,
            clock=lambda: datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
            reference_generator=lambda: f"PL-PGB-{tok}-RB",
        )

        prep = service.prepare_payment(
            setup,
            customer_id=ids["customer_id"],
            service_id=ids["service_id"],
            account_ref=f"MTR-RB-{tok}",
            bill_amount=Decimal("100.00"),
            idempotency_key=f"hook-rb-{tok}",
            agent_id=ids["agent_id"],
        )
        setup.commit()
        assert prep.result.state == PaymentState.SENT_TO_BILLER

        cb_session = SessionLocal()
        try:
            PaymentOutcomePortAdapter(cb_session, service).report_outcome(
                prep.result.reference,
                BillerResult(Outcome.CONFIRMED, biller_reference=f"EC-RB-{tok}"),
            )
            assert published_events == []
            assert len(cb_session.info.get(_PENDING_EVENTS_KEY, [])) == 1

            cb_session.rollback()
            assert published_events == []
            assert _PENDING_EVENTS_KEY not in cb_session.info

            # Subsequent commit on the same session must emit no discarded events.
            cb_session.commit()
            assert published_events == []
        finally:
            cb_session.close()

        verify = SessionLocal()
        try:
            row = repository.get_payment_by_reference(verify, prep.result.reference)
            assert row is not None
            assert row.state == PaymentState.SENT_TO_BILLER.value
            assert get_balances(verify, ids["wallet_id"]) == (Decimal("397.50"), Decimal("102.50"))
            assert get_balances(verify, ids["agent_wallet_id"]) == (
                Decimal("0.00"),
                Decimal("0.00"),
            )

            charge_or_comm_count = verify.execute(
                text(
                    "SELECT COUNT(*) FROM ledger_entries "
                    "WHERE reference_type = 'PAYMENT' AND reference_id = :pid "
                    "AND entry_type IN ('CHARGE', 'COMMISSION')"
                ),
                {"pid": prep.result.payment_id},
            ).scalar_one()
            assert charge_or_comm_count == 0

            charge_audits = verify.execute(
                text(
                    "SELECT COUNT(*) FROM audit_logs "
                    "WHERE target_type = 'PAYMENT' AND target_id = :pid "
                    "AND action = 'PAYMENT_CHARGE'"
                ),
                {"pid": prep.result.payment_id},
            ).scalar_one()
            assert charge_audits == 0

            history = repository.get_payment_history(verify, prep.result.payment_id)
            assert [(h.from_state, h.to_state) for h in history] == [
                (None, "Initiated"),
                ("Initiated", "FundsHeld"),
                ("FundsHeld", "SentToBiller"),
            ]
        finally:
            verify.close()
    finally:
        setup.close()
        _cleanup_pg_test_records(
            customer_ids=customer_ids,
            wallet_ids=wallet_ids,
            biller_ids=biller_ids,
            service_ids=service_ids,
        )


def test_pg_recover_stale_retry_scheduling_rolls_back_and_recovers():
    setup = SessionLocal()
    customer_ids: list[int] = []
    wallet_ids: list[int] = []
    biller_ids: list[int] = []
    service_ids: list[int] = []
    try:
        ids = _seed_pg_prerequisites(setup, wallet_balance=Decimal("500.00"))
        customer_ids = [ids["customer_id"], ids["other_customer_id"], ids["agent_id"]]
        wallet_ids = [ids["wallet_id"], ids["other_wallet_id"], ids["agent_wallet_id"]]
        biller_ids = [ids["biller_id"]]
        service_ids = [ids["service_id"]]

        tok = ids["token"]
        biller_key = ids["biller_name"].lower()
        stale_at = datetime(2026, 12, 15, 11, 50, tzinfo=UTC)
        cutoff = datetime(2026, 12, 15, 11, 55, tzinfo=UTC)
        recovery_now = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        stale = repository.create_payment(
            setup,
            reference=f"PL-PGB-{tok}-RETRB",
            idempotency_key=f"retrb-{tok}",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["biller_id"],
            service_id=ids["service_id"],
            account_ref=f"MTR-RETRB-{tok}",
            bill_amount=Decimal("100.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("102.50"),
            state=PaymentState.SENT_TO_BILLER,
            created_at=stale_at,
        )
        hold_funds(setup, ids["wallet_id"], Decimal("102.50"), "PAYMENT", stale.payment_id)
        setup.commit()
        payment_id = stale.payment_id

        service = PaymentService(
            biller_factory=_FakeBillerFactory({biller_key: _FakeBillerAdapter()}),
            event_publisher=lambda _: None,
            clock=lambda: recovery_now,
        )

        # Session 1 runs recovery + real schedule_retries, inspects uncommitted rows,
        # then rolls back cleanly.
        rec_1 = SessionLocal()
        try:
            res_1, _ = service.recover_stale_sent_payments(rec_1, stale_before=cutoff)
            assert [r.payment_id for r in res_1] == [payment_id]
            in_tx_row = repository.get_payment_by_id(rec_1, payment_id)
            assert in_tx_row is not None
            assert in_tx_row.state == PaymentState.UNKNOWN.value
            in_tx_retries = rec_1.execute(
                text("SELECT COUNT(*) FROM retry_attempts WHERE payment_id = :pid"),
                {"pid": payment_id},
            ).scalar_one()
            assert in_tx_retries == 3
            rec_1.rollback()
        finally:
            rec_1.close()

        verify = SessionLocal()
        try:
            after_rb = repository.get_payment_by_id(verify, payment_id)
            assert after_rb is not None
            assert after_rb.state == PaymentState.SENT_TO_BILLER.value
            assert (
                verify.execute(
                    text("SELECT COUNT(*) FROM retry_attempts WHERE payment_id = :pid"),
                    {"pid": payment_id},
                ).scalar_one()
                == 0
            )
            assert [(h.from_state, h.to_state) for h in repository.get_payment_history(verify, payment_id)] == [
                (None, "SentToBiller"),
            ]
        finally:
            verify.close()

        # Session 2 recovers and commits cleanly.
        rec_2 = SessionLocal()
        try:
            res_2, ev_2 = service.recover_stale_sent_payments(rec_2, stale_before=cutoff)
            assert [r.payment_id for r in res_2] == [payment_id]
            assert len(ev_2) == 1
            rec_2.commit()
        except Exception:
            rec_2.rollback()
            raise
        finally:
            rec_2.close()

        verify_after = SessionLocal()
        try:
            after_commit = repository.get_payment_by_id(verify_after, payment_id)
            assert after_commit is not None
            assert after_commit.state == PaymentState.UNKNOWN.value
            assert (
                verify_after.execute(
                    text("SELECT COUNT(*) FROM retry_attempts WHERE payment_id = :pid"),
                    {"pid": payment_id},
                ).scalar_one()
                == 3
            )
            assert [
                (h.from_state, h.to_state)
                for h in repository.get_payment_history(verify_after, payment_id)
            ] == [
                (None, "SentToBiller"),
                ("SentToBiller", "Unknown"),
            ]
        finally:
            verify_after.close()
    finally:
        setup.close()
        _cleanup_pg_test_records(
            customer_ids=customer_ids,
            wallet_ids=wallet_ids,
            biller_ids=biller_ids,
            service_ids=service_ids,
        )
