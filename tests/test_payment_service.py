import sqlite3
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from app.billers.aquaco import AquaCoAdapter
from app.billers.base import BillerAdapter, BillerResult, BillInquiry, InquiryNotSupported, Outcome
from app.billers.electroco import ElectroCoAdapter
from app.billers.factory import UnknownBiller
from app.payments import repository
from app.payments.models import PaymentState
from app.payments.service import (
    AgentNotFoundError,
    IdempotencyConflictError,
    InquiryUnsupportedError,
    InvalidPaymentAmountError,
    PaymentOutcomePortAdapter,
    PaymentQueryPortAdapter,
    PaymentService,
    ServiceUnavailableError,
)
from app.payments.state import InvalidStateTransition
from app.reconciliation.models import PaymentRecord
from app.wallet.repository import add_entry, get_balances

_SQLITE_DECIMAL_COLUMNS = frozenset(
    {
        "amount",
        "min_amount",
        "max_amount",
        "fixed_amount",
        "percentage",
        "minimum_fee",
        "threshold_amount",
        "fee_below_threshold",
        "fee_above_threshold",
    }
)
_SQLITE_DATE_COLUMNS = frozenset({"start_date", "end_date", "effective_from", "effective_to"})


class _DecimalCompatCursor(sqlite3.Cursor):
    """Bridges sqlite3's lack of native Decimal bind/return types for raw text() SQL."""

    @staticmethod
    def _adapt_value(value):
        if isinstance(value, Decimal):
            return str(value)
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, date):
            return value.isoformat()
        return value

    @classmethod
    def _adapt_params(cls, parameters):
        if isinstance(parameters, dict):
            return {k: cls._adapt_value(v) for k, v in parameters.items()}
        if isinstance(parameters, (list, tuple)):
            return tuple(cls._adapt_value(v) for v in parameters)
        return parameters

    def _convert_row(self, row):
        if row is None or not self.description:
            return row
        names = [col[0] for col in self.description]
        converted = []
        for name, val in zip(names, row, strict=True):
            if name in _SQLITE_DECIMAL_COLUMNS and isinstance(val, (int, float, str)):
                converted.append(Decimal(str(val)))
            elif name in _SQLITE_DATE_COLUMNS and isinstance(val, str):
                converted.append(date.fromisoformat(val))
            else:
                converted.append(val)
        return tuple(converted)

    def execute(self, sql, parameters=(), /):
        normalized = sql.replace(" FOR UPDATE", "") if " FOR UPDATE" in sql else sql
        return super().execute(normalized, self._adapt_params(parameters))

    def executemany(self, sql, seq_of_parameters, /):
        adapted = [self._adapt_params(p) for p in seq_of_parameters]
        return super().executemany(sql, adapted)

    def fetchone(self):
        return self._convert_row(super().fetchone())

    def fetchall(self):
        return [self._convert_row(r) for r in super().fetchall()]


class _DecimalCompatConnection(sqlite3.Connection):
    def cursor(self, factory=_DecimalCompatCursor):
        return super().cursor(factory)


def _build_sqlite_engine():
    engine = create_engine(
        "sqlite:///:memory:",
        creator=lambda: sqlite3.connect(
            ":memory:",
            factory=_DecimalCompatConnection,
            check_same_thread=False,
        ),
    )

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(dbapi_conn, _):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    script_dir = ScriptDirectory.from_config(Config("alembic.ini"))
    revisions = list(reversed(list(script_dir.walk_revisions("base", "head"))))

    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            for rev in revisions:
                rev.module.upgrade()

    return engine


@pytest.fixture
def svc_db():
    engine = _build_sqlite_engine()
    with Session(engine) as session:
        yield session
    engine.dispose()


class FakeBillerAdapter(BillerAdapter):
    def __init__(
        self,
        *,
        inquiry_amount: Decimal | None = Decimal("350.00"),
        inquiry_exception: Exception | None = None,
        pay_result: BillerResult | None = None,
        pay_exception: Exception | None = None,
        on_pay=None,
    ) -> None:
        self.inquiry_amount = inquiry_amount
        self.inquiry_exception = inquiry_exception
        self.pay_result = (
            pay_result
            if pay_result is not None
            else BillerResult(Outcome.CONFIRMED, biller_reference="EXT-1")
        )
        self.pay_exception = pay_exception
        self.on_pay = on_pay
        self.inquire_calls: list[str] = []
        self.pay_calls: list[tuple[str, Decimal]] = []

    def inquire(self, account_ref: str) -> BillInquiry:
        self.inquire_calls.append(account_ref)
        if self.inquiry_exception is not None:
            raise self.inquiry_exception
        if self.inquiry_amount is None:
            raise InquiryNotSupported("no inquiry")
        return BillInquiry(amount_due=self.inquiry_amount)

    def pay(self, reference: str, amount: Decimal) -> BillerResult:
        self.pay_calls.append((reference, amount))
        if self.on_pay is not None:
            self.on_pay(reference, amount)
        if self.pay_exception is not None:
            raise self.pay_exception
        return self.pay_result

    def query_status(self, reference: str) -> BillerResult:
        return self.pay_result


class FakeBillerFactory:
    def __init__(self, adapters: dict[str, FakeBillerAdapter]) -> None:
        self._adapters = adapters

    def for_biller(self, code: str) -> BillerAdapter:
        if code not in self._adapters:
            raise UnknownBiller(code)
        return self._adapters[code]


def _seed_catalog_and_users(db: Session, *, wallet_balance: Decimal = Decimal("1000.00")) -> dict:
    customer_id = db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash, account_type, "
            "verification_level, status) "
            "VALUES ('Sara', '01000000001', 'hash', 'CUSTOMER', 'BASIC', 'ACTIVE') "
            "RETURNING customer_id"
        )
    ).scalar_one()
    wallet_id = db.execute(
        text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
        {"c": customer_id},
    ).scalar_one()
    if wallet_balance > 0:
        add_entry(db, wallet_id, "TOP_UP", wallet_balance)

    agent_id = db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash, account_type, "
            "verification_level, status) "
            "VALUES ('Agent Ali', '01000000002', 'hash', 'AGENT', 'VERIFIED', 'ACTIVE') "
            "RETURNING customer_id"
        )
    ).scalar_one()
    agent_wallet_id = db.execute(
        text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
        {"c": agent_id},
    ).scalar_one()

    electro_id = db.execute(
        text("INSERT INTO billers (name) VALUES ('ElectroCo') RETURNING biller_id")
    ).scalar_one()
    electro_service_id = db.execute(
        text(
            "INSERT INTO services (biller_id, name, min_amount, max_amount) "
            "VALUES (:b, 'Electricity', 5.00, 10000.00) RETURNING service_id"
        ),
        {"b": electro_id},
    ).scalar_one()
    db.execute(
        text(
            "INSERT INTO fee_rules (service_id, fee_type, fixed_amount) "
            "VALUES (:s, 'FIXED', 2.50)"
        ),
        {"s": electro_service_id},
    )

    topup_id = db.execute(
        text("INSERT INTO billers (name) VALUES ('TopUpNet') RETURNING biller_id")
    ).scalar_one()
    topup_service_id = db.execute(
        text(
            "INSERT INTO services (biller_id, name, min_amount, max_amount) "
            "VALUES (:b, 'Mobile top-up', 5.00, 10000.00) RETURNING service_id"
        ),
        {"b": topup_id},
    ).scalar_one()
    db.execute(
        text(
            "INSERT INTO fee_rules (service_id, fee_type, percentage, minimum_fee) "
            "VALUES (:s, 'PERCENTAGE', 1.50, 1.00)"
        ),
        {"s": topup_service_id},
    )

    db.commit()
    return {
        "customer_id": customer_id,
        "wallet_id": wallet_id,
        "agent_id": agent_id,
        "agent_wallet_id": agent_wallet_id,
        "electro_id": electro_id,
        "electro_service_id": electro_service_id,
        "topup_id": topup_id,
        "topup_service_id": topup_service_id,
    }


def _make_service(
    adapters: dict[str, FakeBillerAdapter],
    *,
    published: list[dict] | None = None,
    publisher_error: Exception | None = None,
    now: datetime = datetime(2026, 12, 15, 12, 0, tzinfo=UTC),
    stale_seconds: int = 60,
) -> tuple[PaymentService, list[dict]]:
    events = published if published is not None else []
    counter = {"n": 0}

    def _publish(event: dict) -> None:
        if publisher_error is not None:
            raise publisher_error
        events.append(event)

    def _next_ref() -> str:
        counter["n"] += 1
        return f"PL-{counter['n']}"

    service = PaymentService(
        biller_factory=FakeBillerFactory(adapters),
        event_publisher=_publish,
        clock=lambda: now,
        reference_generator=_next_ref,
        stale_payment_seconds=stale_seconds,
    )
    return service, events


def test_inquire_bill_returns_quote_and_handles_unsupported_or_invalid_service(svc_db):
    ids = _seed_catalog_and_users(svc_db)
    service, _ = _make_service(
        {
            "electroco": FakeBillerAdapter(inquiry_amount=Decimal("350.00")),
            "topupnet": FakeBillerAdapter(inquiry_amount=None),
        }
    )

    quote = service.inquire_bill(svc_db, service_id=ids["electro_service_id"], account_ref="MTR-1")
    assert quote.bill_amount == Decimal("350.00")
    assert quote.fee_amount == Decimal("2.50")
    assert quote.total_amount == Decimal("352.50")
    assert quote.biller_name == "ElectroCo"

    with pytest.raises(InquiryUnsupportedError):
        service.inquire_bill(svc_db, service_id=ids["topup_service_id"], account_ref="0100")

    with pytest.raises(ServiceUnavailableError):
        service.inquire_bill(svc_db, service_id=999999, account_ref="MTR-1")


def test_happy_path_persists_sent_before_biller_call_charges_wallet_and_credits_agent(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    observed_during_biller_call: list[tuple[str, Decimal, Decimal]] = []

    def check_state_before_reply(reference: str, amount: Decimal) -> None:
        # Must already be SentToBiller and held in DB before the HTTP call happens.
        with Session(svc_db.get_bind()) as reader:
            row = repository.get_payment_by_reference(reader, reference)
            avail, held = get_balances(reader, ids["wallet_id"])
            observed_during_biller_call.append((row.state, avail, held))

    adapter = FakeBillerAdapter(
        pay_result=BillerResult(Outcome.CONFIRMED, biller_reference="EC-99"),
        on_pay=check_state_before_reply,
    )
    service, events = _make_service({"electroco": adapter})

    prepared = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("350.00"),
        idempotency_key="idem-1",
        agent_id=ids["agent_id"],
    )
    assert prepared.needs_biller_call is True
    assert prepared.result.state == PaymentState.SENT_TO_BILLER
    svc_db.commit()  # Caller commits Phase 1 before HTTP call

    biller_result = service.call_biller(
        biller_code=prepared.biller_code,
        reference=prepared.result.reference,
        bill_amount=prepared.result.bill_amount,
    )
    assert observed_during_biller_call == [
        ("SentToBiller", Decimal("147.50"), Decimal("352.50"))
    ]

    settled, event = service.settle_payment(svc_db, prepared.result.reference, biller_result)
    svc_db.commit()  # Caller commits Phase 3 before publishing
    assert events == []
    service.publish_event_safely(event)

    assert settled.state == PaymentState.COMPLETED
    assert settled.biller_reference == "EC-99"
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("147.50"), Decimal("0.00"))
    # Agent gets 40% of 2.50 = 1.00
    assert get_balances(svc_db, ids["agent_wallet_id"]) == (Decimal("1.00"), Decimal("0.00"))

    _, history = service.get_payment_details(svc_db, settled.reference)
    assert [(h.from_state, h.to_state) for h in history] == [
        (None, "Initiated"),
        ("Initiated", "FundsHeld"),
        ("FundsHeld", "SentToBiller"),
        ("SentToBiller", "Completed"),
    ]
    assert len(events) == 1
    assert events[0]["event_type"] == "payment.completed"
    assert events[0]["phone"] == "01000000001"


def test_service_limits_validate_before_creating_payment(svc_db):
    ids = _seed_catalog_and_users(svc_db)
    svc_db.execute(
        text("UPDATE services SET min_amount = 20.00, max_amount = 500.00 WHERE service_id = :s"),
        {"s": ids["electro_service_id"]},
    )
    svc_db.commit()

    adapter = FakeBillerAdapter()
    service, _ = _make_service({"electroco": adapter})

    with pytest.raises(InvalidPaymentAmountError):
        service.prepare_payment(
            svc_db,
            customer_id=ids["customer_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-1",
            bill_amount=Decimal("10.00"),
            idempotency_key="svc-low",
        )

    with pytest.raises(InvalidPaymentAmountError):
        service.prepare_payment(
            svc_db,
            customer_id=ids["customer_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-1",
            bill_amount=Decimal("600.00"),
            idempotency_key="svc-high",
        )

    assert repository.get_payment_by_idempotency_key(svc_db, ids["customer_id"], "svc-low") is None
    assert adapter.pay_calls == []


def test_idempotency_replay_and_conflict_before_fraud_or_hold(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    adapter = FakeBillerAdapter()
    service, _ = _make_service({"electroco": adapter})

    service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        idempotency_key="same-key",
    )
    svc_db.commit()

    # Replay while payment is still SentToBiller must NOT hold again or call biller again.
    replay_in_flight = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        idempotency_key="same-key",
    )
    assert replay_in_flight.needs_biller_call is False
    assert replay_in_flight.result.replayed is True
    assert replay_in_flight.result.state == PaymentState.SENT_TO_BILLER
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("397.50"), Decimal("102.50"))
    assert adapter.pay_calls == []

    # Payload mismatch with same key raises IdempotencyConflictError (409).
    with pytest.raises(IdempotencyConflictError):
        service.prepare_payment(
            svc_db,
            customer_id=ids["customer_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-1",
            bill_amount=Decimal("200.00"),
            idempotency_key="same-key",
        )


def test_fraud_velocity_and_insufficient_funds_reject_without_hold_or_biller_call(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("50.00"))
    adapter = FakeBillerAdapter()
    t0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    service, events = _make_service({"electroco": adapter}, now=t0)

    # Insufficient funds -> Rejected, no hold, no biller call, payment.failed event
    low = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        idempotency_key="low-funds",
    )
    svc_db.commit()
    service.publish_event_safely(low.event)

    assert low.needs_biller_call is False
    assert low.result.state == PaymentState.REJECTED
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("50.00"), Decimal("0.00"))
    assert adapter.pay_calls == []
    assert events[-1]["event_type"] == "payment.failed"

    # Seed 4 more prior attempts in the last 60s (total 5 prior including low-funds)
    for i in range(4):
        repository.create_payment(
            svc_db,
            reference=f"PL-SEED-{i}",
            idempotency_key=f"seed-{i}",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["electro_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-1",
            bill_amount=Decimal("10.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("12.50"),
            state=PaymentState.COMPLETED,
            created_at=t0 - timedelta(seconds=10 + i),
        )
    svc_db.commit()

    sixth = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("10.00"),
        idempotency_key="sixth",
    )
    svc_db.commit()
    assert sixth.result.state == PaymentState.REJECTED
    profile = repository.get_customer_fraud_profile(svc_db, ids["customer_id"])
    assert profile.blocked_until == t0 + timedelta(minutes=10)


def test_biller_refusal_releases_hold_to_refunded_and_emits_payment_failed_with_reason(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("200.00"))
    adapter = FakeBillerAdapter(pay_result=BillerResult(Outcome.REFUSED, reason_code="AMOUNT_ABOVE_BILL"))
    service, events = _make_service({"electroco": adapter})

    prep = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        idempotency_key="refuse-1",
    )
    svc_db.commit()

    res = service.call_biller(
        biller_code=prep.biller_code,
        reference=prep.result.reference,
        bill_amount=prep.result.bill_amount,
    )
    settled, event = service.settle_payment(svc_db, prep.result.reference, res)
    svc_db.commit()
    service.publish_event_safely(event)

    assert settled.state == PaymentState.REFUNDED
    assert settled.reason == "AMOUNT_ABOVE_BILL"
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("200.00"), Decimal("0.00"))
    assert events[-1]["event_type"] == "payment.failed"
    assert events[-1]["reason"] == "AMOUNT_ABOVE_BILL"


def test_timeout_moves_to_unknown_schedules_retries_once_and_keeps_hold(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("200.00"))
    adapter = FakeBillerAdapter(pay_exception=RuntimeError("socket timeout"))
    service, events = _make_service({"electroco": adapter})

    prep = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        idempotency_key="timeout-1",
    )
    svc_db.commit()

    res = service.call_biller(
        biller_code=prep.biller_code,
        reference=prep.result.reference,
        bill_amount=prep.result.bill_amount,
    )
    assert res.outcome == Outcome.NO_ANSWER

    settled, event = service.settle_payment(svc_db, prep.result.reference, res)
    svc_db.commit()
    service.publish_event_safely(event)

    assert settled.state == PaymentState.UNKNOWN
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("97.50"), Decimal("102.50"))
    assert events[-1]["event_type"] == "payment.unknown"

    retry_count = svc_db.execute(
        text("SELECT COUNT(*) FROM retry_attempts WHERE payment_id = :p"),
        {"p": settled.payment_id},
    ).scalar_one()
    assert retry_count == 3

    # A second NO_ANSWER while already Unknown must not schedule duplicate retries.
    settled2, event2 = service.settle_payment(svc_db, prep.result.reference, res)
    svc_db.commit()
    assert settled2.state == PaymentState.UNKNOWN
    assert event2 is None
    retry_count_after = svc_db.execute(
        text("SELECT COUNT(*) FROM retry_attempts WHERE payment_id = :p"),
        {"p": settled.payment_id},
    ).scalar_one()
    assert retry_count_after == 3


def test_broker_failure_does_not_roll_back_completed_payment(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("200.00"))
    adapter = FakeBillerAdapter(pay_result=BillerResult(Outcome.CONFIRMED, biller_reference="EC-OK"))
    service, _ = _make_service({"electroco": adapter}, publisher_error=RuntimeError("RabbitMQ down"))

    prep = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        idempotency_key="broker-down",
    )
    svc_db.commit()

    res = service.call_biller(
        biller_code=prep.biller_code,
        reference=prep.result.reference,
        bill_amount=prep.result.bill_amount,
    )
    settled, event = service.settle_payment(svc_db, prep.result.reference, res)
    svc_db.commit()

    # Must not raise or undo Completed state.
    service.publish_event_safely(event)
    assert repository.get_payment_by_reference(svc_db, settled.reference).state == "Completed"
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("97.50"), Decimal("0.00"))


def test_async_accepted_and_outcome_port_after_commit_and_rollback(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("300.00"))
    adapter = FakeBillerAdapter(pay_result=BillerResult(Outcome.ACCEPTED))
    events: list[dict] = []
    service, _ = _make_service({"topupnet": adapter}, published=events)

    prep = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["topup_service_id"],
        account_ref="01012345678",
        bill_amount=Decimal("100.00"),
        idempotency_key="async-1",
    )
    svc_db.commit()

    res = service.call_biller(
        biller_code=prep.biller_code,
        reference=prep.result.reference,
        bill_amount=prep.result.bill_amount,
    )
    settled, event = service.settle_payment(svc_db, prep.result.reference, res)
    svc_db.commit()
    assert settled.state == PaymentState.SENT_TO_BILLER
    assert event is None

    port = PaymentOutcomePortAdapter(svc_db, service)

    # Rollback before commit must discard the queued notification event.
    port.report_outcome(settled.reference, BillerResult(Outcome.CONFIRMED))
    assert events == []  # not published prior to commit
    svc_db.rollback()
    assert events == []
    assert repository.get_payment_by_reference(svc_db, settled.reference).state == "SentToBiller"

    # Commit publishes exactly once; duplicate callback does nothing.
    port.report_outcome(settled.reference, BillerResult(Outcome.CONFIRMED, biller_reference="TU-1"))
    assert events == []  # still waiting for commit
    svc_db.commit()
    assert len(events) == 1
    assert events[0]["event_type"] == "payment.completed"
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("198.50"), Decimal("0.00"))

    port.report_outcome(settled.reference, BillerResult(Outcome.CONFIRMED))
    svc_db.commit()
    assert len(events) == 1


def test_query_port_and_stale_recovery_and_support_block_unblock(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    t0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    adapter = FakeBillerAdapter(pay_result=BillerResult(Outcome.ACCEPTED))
    events: list[dict] = []
    service, _ = _make_service({"topupnet": adapter}, published=events, now=t0, stale_seconds=60)

    # Stale SentToBiller (created 90s ago) + fresh SentToBiller (created 10s ago) + Rejected
    stale = repository.create_payment(
        svc_db,
        reference="PL-STALE",
        idempotency_key="st-1",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["topup_id"],
        service_id=ids["topup_service_id"],
        account_ref="0100",
        bill_amount=Decimal("50.00"),
        fee_amount=Decimal("1.00"),
        total_amount=Decimal("51.00"),
        state=PaymentState.SENT_TO_BILLER,
        created_at=t0 - timedelta(seconds=90),
    )
    fresh = repository.create_payment(
        svc_db,
        reference="PL-FRESH",
        idempotency_key="st-2",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["topup_id"],
        service_id=ids["topup_service_id"],
        account_ref="0100",
        bill_amount=Decimal("60.00"),
        fee_amount=Decimal("1.00"),
        total_amount=Decimal("61.00"),
        state=PaymentState.SENT_TO_BILLER,
        created_at=t0 - timedelta(seconds=10),
    )
    repository.create_payment(
        svc_db,
        reference="PL-REJ",
        idempotency_key="st-3",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["topup_id"],
        service_id=ids["topup_service_id"],
        account_ref="0100",
        bill_amount=Decimal("70.00"),
        fee_amount=Decimal("1.00"),
        total_amount=Decimal("71.00"),
        state=PaymentState.REJECTED,
        created_at=t0 - timedelta(seconds=90),
    )
    svc_db.commit()

    recovered, rec_events = service.recover_stale_sent_payments(svc_db)
    svc_db.commit()
    for ev in rec_events:
        service.publish_event_safely(ev)

    assert [r.reference for r in recovered] == [stale.reference]
    assert repository.get_payment_by_reference(svc_db, stale.reference).state == "Unknown"
    assert repository.get_payment_by_reference(svc_db, fresh.reference).state == "SentToBiller"
    assert adapter.pay_calls == []  # recovery never resubmits pay()
    assert len(events) == 1 and events[0]["event_type"] == "payment.unknown"

    # PaymentQueryPortAdapter excludes Rejected and maps bill_amount -> PaymentRecord.amount
    query_port = PaymentQueryPortAdapter(svc_db)
    records = query_port.payments_for(ids["topup_id"], date(2026, 12, 15))
    assert records == [
        PaymentRecord(stale.payment_id, stale.reference, Decimal("50.00"), "Unknown"),
        PaymentRecord(fresh.payment_id, fresh.reference, Decimal("60.00"), "SentToBiller"),
    ]

    # Support block & unblock
    service.block_customer(
        svc_db,
        customer_id=ids["customer_id"],
        actor_id=ids["agent_id"],
        actor_role="SUPPORT",
        reason="suspected fraud",
    )
    svc_db.commit()
    blocked_res = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["topup_service_id"],
        account_ref="0100",
        bill_amount=Decimal("20.00"),
        idempotency_key="while-blocked",
    )
    svc_db.commit()
    assert blocked_res.result.state == PaymentState.REJECTED

    service.unblock_customer(
        svc_db,
        customer_id=ids["customer_id"],
        actor_id=ids["agent_id"],
        actor_role="SUPPORT",
        reason="verified",
    )
    svc_db.commit()
    unblocked_res = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["topup_service_id"],
        account_ref="0100",
        bill_amount=Decimal("20.00"),
        idempotency_key="after-unblock",
    )
    svc_db.commit()
    assert unblocked_res.result.state == PaymentState.SENT_TO_BILLER


def test_apply_biller_outcome_rejects_invalid_transition_before_wallet_mutation(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    service, _ = _make_service({"electroco": FakeBillerAdapter()})

    # Hold money on a separate payment so the wallet has held balance (> 0).
    p_held = repository.create_payment(
        svc_db,
        reference="PL-HELD-OTHER",
        idempotency_key="held-other",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["electro_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        state=PaymentState.FUNDS_HELD,
    )
    add_entry(svc_db, ids["wallet_id"], "HOLD", Decimal("102.50"), "PAYMENT", p_held.payment_id)

    p_init = repository.create_payment(
        svc_db,
        reference="PL-INIT-BAD",
        idempotency_key="init-bad",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["electro_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        state=PaymentState.INITIATED,
    )
    p_failed = repository.create_payment(
        svc_db,
        reference="PL-FAILED-BAD",
        idempotency_key="failed-bad",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["electro_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        state=PaymentState.FAILED,
    )
    svc_db.commit()

    before_entries = svc_db.execute(text("SELECT COUNT(*) FROM ledger_entries")).scalar_one()

    for bad_payment in (p_init, p_failed):
        expected_state = bad_payment.state
        with pytest.raises(InvalidStateTransition):
            service.apply_biller_outcome(
                svc_db, bad_payment.reference, BillerResult(Outcome.CONFIRMED)
            )
        assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("397.50"), Decimal("102.50"))
        assert svc_db.execute(text("SELECT COUNT(*) FROM ledger_entries")).scalar_one() == (
            before_entries
        )
        assert repository.get_payment_by_reference(svc_db, bad_payment.reference).state == (
            expected_state
        )


def test_adapter_availability_and_inquiry_transport_errors(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))

    # Empty factory: missing adapter configuration must fail cleanly in inquire & prepare.
    unconfigured_svc, _ = _make_service({})
    with pytest.raises(ServiceUnavailableError):
        unconfigured_svc.inquire_bill(
            svc_db, service_id=ids["electro_service_id"], account_ref="MTR-1"
        )
    with pytest.raises(ServiceUnavailableError):
        unconfigured_svc.prepare_payment(
            svc_db,
            customer_id=ids["customer_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-1",
            bill_amount=Decimal("100.00"),
            idempotency_key="no-adapter",
        )
    assert repository.get_payment_by_idempotency_key(svc_db, ids["customer_id"], "no-adapter") is None
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("500.00"), Decimal("0.00"))

    # call_biller with missing adapter returns NO_ANSWER instead of unhandled exception.
    assert unconfigured_svc.call_biller(
        biller_code="electroco", reference="PL-1", bill_amount=Decimal("100.00")
    ) == BillerResult(Outcome.NO_ANSWER)

    # Transport timeout during inquiry maps to ServiceUnavailableError.
    timeout_adapter = FakeBillerAdapter(inquiry_exception=httpx.TimeoutException("timed out"))
    timeout_svc, _ = _make_service({"electroco": timeout_adapter})
    with pytest.raises(ServiceUnavailableError):
        timeout_svc.inquire_bill(
            svc_db, service_id=ids["electro_service_id"], account_ref="MTR-1"
        )


def test_bill_amount_precision_and_account_ref_validation(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    service, _ = _make_service({"electroco": FakeBillerAdapter()})

    with pytest.raises(InvalidPaymentAmountError, match="2 decimal places"):
        service.prepare_payment(
            svc_db,
            customer_id=ids["customer_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-1",
            bill_amount=Decimal("100.123"),
            idempotency_key="bad-scale",
        )

    for bad_ref in ("", "   "):
        with pytest.raises(ValueError, match="account_ref"):
            service.inquire_bill(svc_db, service_id=ids["electro_service_id"], account_ref=bad_ref)
        with pytest.raises(ValueError, match="account_ref"):
            service.prepare_payment(
                svc_db,
                customer_id=ids["customer_id"],
                service_id=ids["electro_service_id"],
                account_ref=bad_ref,
                bill_amount=Decimal("100.00"),
                idempotency_key="bad-ref",
            )

    assert repository.get_payment_by_idempotency_key(svc_db, ids["customer_id"], "bad-scale") is None
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("500.00"), Decimal("0.00"))


def test_zero_fee_promotion_with_agent_does_not_credit_zero_commission(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    svc_db.execute(
        text(
            "INSERT INTO promotions (biller_id, start_date, end_date, is_active) "
            "VALUES (:b, '2026-12-01', '2026-12-31', true)"
        ),
        {"b": ids["electro_id"]},
    )
    svc_db.commit()

    service, _ = _make_service({"electroco": FakeBillerAdapter()})
    prep = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        idempotency_key="promo-agent",
        agent_id=ids["agent_id"],
    )
    assert prep.result.fee_amount == Decimal("0.00")
    assert prep.result.total_amount == Decimal("100.00")
    svc_db.commit()

    res = service.call_biller(
        biller_code=prep.biller_code,
        reference=prep.result.reference,
        bill_amount=prep.result.bill_amount,
    )
    settled, _ = service.settle_payment(svc_db, prep.result.reference, res)
    svc_db.commit()

    assert settled.state == PaymentState.COMPLETED
    assert get_balances(svc_db, ids["agent_wallet_id"]) == (Decimal("0.00"), Decimal("0.00"))
    commission_rows = svc_db.execute(
        text("SELECT COUNT(*) FROM ledger_entries WHERE entry_type = 'COMMISSION'")
    ).scalar_one()
    assert commission_rows == 0


def test_unknown_payment_callback_resolves_confirmed_and_refused(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    events: list[dict] = []
    service, _ = _make_service({"electroco": FakeBillerAdapter()}, published=events)
    port = PaymentOutcomePortAdapter(svc_db, service)

    p_confirm = repository.create_payment(
        svc_db,
        reference="PL-UNK-OK",
        idempotency_key="unk-ok",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["electro_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("100.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("102.50"),
        state=PaymentState.UNKNOWN,
    )
    add_entry(svc_db, ids["wallet_id"], "HOLD", Decimal("102.50"), "PAYMENT", p_confirm.payment_id)

    p_refuse = repository.create_payment(
        svc_db,
        reference="PL-UNK-NO",
        idempotency_key="unk-no",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["electro_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("200.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("202.50"),
        state=PaymentState.UNKNOWN,
    )
    add_entry(svc_db, ids["wallet_id"], "HOLD", Decimal("202.50"), "PAYMENT", p_refuse.payment_id)
    svc_db.commit()

    port.report_outcome(p_confirm.reference, BillerResult(Outcome.CONFIRMED, biller_reference="EC-1"))
    port.report_outcome(p_refuse.reference, BillerResult(Outcome.REFUSED, reason_code="EXPIRED"))
    svc_db.commit()

    assert repository.get_payment_by_reference(svc_db, p_confirm.reference).state == "Completed"
    assert repository.get_payment_by_reference(svc_db, p_refuse.reference).state == "Refunded"
    # 500 - 102.50 charged, 202.50 released -> 397.50 available, 0 held
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("397.50"), Decimal("0.00"))
    assert [e["event_type"] for e in events] == ["payment.completed", "payment.failed"]
    assert events[1]["reason"] == "EXPIRED"


def test_invalid_agent_id_and_agent_idempotency_conflict(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    service, _ = _make_service({"electroco": FakeBillerAdapter()})

    with pytest.raises(AgentNotFoundError):
        service.prepare_payment(
            svc_db,
            customer_id=ids["customer_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-1",
            bill_amount=Decimal("50.00"),
            idempotency_key="bad-agent-1",
            agent_id=999999,
        )

    # Regular customer cannot be passed as agent_id.
    with pytest.raises(AgentNotFoundError):
        service.prepare_payment(
            svc_db,
            customer_id=ids["customer_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-1",
            bill_amount=Decimal("50.00"),
            idempotency_key="bad-agent-2",
            agent_id=ids["customer_id"],
        )

    service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("50.00"),
        idempotency_key="agent-idem",
        agent_id=ids["agent_id"],
    )
    svc_db.commit()

    with pytest.raises(IdempotencyConflictError):
        service.prepare_payment(
            svc_db,
            customer_id=ids["customer_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-1",
            bill_amount=Decimal("50.00"),
            idempotency_key="agent-idem",
            agent_id=None,
        )


def test_daily_limit_rejection_and_cairo_midnight_rollover(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("10000.00"))
    # 21:59 UTC on Dec 15 == 23:59 Cairo on Dec 15.
    clock_state = {"now": datetime(2026, 12, 15, 21, 59, tzinfo=UTC)}
    adapter = FakeBillerAdapter()
    service = PaymentService(
        biller_factory=FakeBillerFactory({"electroco": adapter}),
        event_publisher=lambda _: None,
        clock=lambda: clock_state["now"],
    )

    repository.create_payment(
        svc_db,
        reference="PL-DAILY-PRIOR",
        idempotency_key="daily-prior",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["electro_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("4900.00"),
        fee_amount=Decimal("2.50"),
        total_amount=Decimal("4902.50"),
        state=PaymentState.COMPLETED,
        created_at=datetime(2026, 12, 15, 10, 0, tzinfo=UTC),
    )
    svc_db.commit()

    rejected = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("200.00"),
        idempotency_key="over-daily",
    )
    svc_db.commit()
    assert rejected.result.state == PaymentState.REJECTED
    assert "daily" in rejected.result.reason.lower()
    assert adapter.pay_calls == []

    # 22:01 UTC on Dec 15 == 00:01 Cairo on Dec 16 -> daily usage resets to 0.00.
    clock_state["now"] = datetime(2026, 12, 15, 22, 1, tzinfo=UTC)
    allowed = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("200.00"),
        idempotency_key="after-cairo-midnight",
    )
    svc_db.commit()
    assert allowed.needs_biller_call is True
    assert allowed.result.state == PaymentState.SENT_TO_BILLER


def test_apply_biller_outcome_validates_accepted_state(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    service, events = _make_service({"topupnet": FakeBillerAdapter()})

    p_held = repository.create_payment(
        svc_db,
        reference="PL-ACC-HOLD",
        idempotency_key="acc-hold",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["topup_id"],
        service_id=ids["topup_service_id"],
        account_ref="0100",
        bill_amount=Decimal("50.00"),
        fee_amount=Decimal("1.00"),
        total_amount=Decimal("51.00"),
        state=PaymentState.FUNDS_HELD,
    )
    add_entry(svc_db, ids["wallet_id"], "HOLD", Decimal("51.00"), "PAYMENT", p_held.payment_id)

    p_init = repository.create_payment(
        svc_db,
        reference="PL-ACC-INIT",
        idempotency_key="acc-init",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["topup_id"],
        service_id=ids["topup_service_id"],
        account_ref="0100",
        bill_amount=Decimal("50.00"),
        fee_amount=Decimal("1.00"),
        total_amount=Decimal("51.00"),
        state=PaymentState.INITIATED,
    )
    p_failed = repository.create_payment(
        svc_db,
        reference="PL-ACC-FAIL",
        idempotency_key="acc-fail",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["topup_id"],
        service_id=ids["topup_service_id"],
        account_ref="0100",
        bill_amount=Decimal("50.00"),
        fee_amount=Decimal("1.00"),
        total_amount=Decimal("51.00"),
        state=PaymentState.FAILED,
    )
    p_sent = repository.create_payment(
        svc_db,
        reference="PL-ACC-SENT",
        idempotency_key="acc-sent",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["topup_id"],
        service_id=ids["topup_service_id"],
        account_ref="0100",
        bill_amount=Decimal("50.00"),
        fee_amount=Decimal("1.00"),
        total_amount=Decimal("51.00"),
        state=PaymentState.SENT_TO_BILLER,
    )
    p_unknown = repository.create_payment(
        svc_db,
        reference="PL-ACC-UNK",
        idempotency_key="acc-unk",
        customer_id=ids["customer_id"],
        wallet_id=ids["wallet_id"],
        biller_id=ids["topup_id"],
        service_id=ids["topup_service_id"],
        account_ref="0100",
        bill_amount=Decimal("50.00"),
        fee_amount=Decimal("1.00"),
        total_amount=Decimal("51.00"),
        state=PaymentState.UNKNOWN,
    )
    svc_db.commit()

    before_entries = svc_db.execute(text("SELECT COUNT(*) FROM ledger_entries")).scalar_one()

    for bad_payment in (p_init, p_held, p_failed):
        expected_state = bad_payment.state
        with pytest.raises(InvalidStateTransition) as exc:
            service.apply_biller_outcome(
                svc_db, bad_payment.reference, BillerResult(Outcome.ACCEPTED)
            )
        assert exc.value.current_state == PaymentState(expected_state)
        assert exc.value.action == "accept"
        assert repository.get_payment_by_reference(svc_db, bad_payment.reference).state == (
            expected_state
        )
        assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("449.00"), Decimal("51.00"))
        assert svc_db.execute(text("SELECT COUNT(*) FROM ledger_entries")).scalar_one() == (
            before_entries
        )

    for valid_payment, expected in (
        (p_sent, PaymentState.SENT_TO_BILLER),
        (p_unknown, PaymentState.UNKNOWN),
    ):
        res, evt = service.apply_biller_outcome(
            svc_db, valid_payment.reference, BillerResult(Outcome.ACCEPTED)
        )
        assert res.state == expected
        assert evt is None
        assert repository.get_payment_by_reference(svc_db, valid_payment.reference).state == (
            expected.value
        )
    assert events == []
    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("449.00"), Decimal("51.00"))
    assert svc_db.execute(text("SELECT COUNT(*) FROM ledger_entries")).scalar_one() == (
        before_entries
    )


def test_account_ref_whitespace_normalization_and_max_length(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    adapter = FakeBillerAdapter(inquiry_amount=Decimal("120.00"))
    service, _ = _make_service({"electroco": adapter})

    quote = service.inquire_bill(
        svc_db, service_id=ids["electro_service_id"], account_ref="  MTR-1  "
    )
    assert adapter.inquire_calls == ["MTR-1"]
    assert quote.account_ref == "MTR-1"

    prep = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="  MTR-1  ",
        bill_amount=Decimal("120.00"),
        idempotency_key="trim-idem",
    )
    svc_db.commit()

    stored = repository.get_payment_by_reference(svc_db, prep.result.reference)
    assert stored is not None
    assert stored.account_ref == "MTR-1"

    # Replay without spaces matches the stripped stored account_ref; different ref conflicts.
    replay = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("120.00"),
        idempotency_key="trim-idem",
    )
    assert replay.result.replayed is True
    assert replay.result.payment_id == stored.payment_id

    with pytest.raises(IdempotencyConflictError):
        service.prepare_payment(
            svc_db,
            customer_id=ids["customer_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-2",
            bill_amount=Decimal("120.00"),
            idempotency_key="trim-idem",
        )

    # Exactly 100 chars after stripping succeeds; >100 chars fails before DB writes.
    max_ok = "  " + ("X" * 100) + "  "
    ok_100 = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref=max_ok,
        bill_amount=Decimal("20.00"),
        idempotency_key="exact-100",
    )
    svc_db.commit()
    assert len(repository.get_payment_by_reference(svc_db, ok_100.result.reference).account_ref) == 100

    before_balances = get_balances(svc_db, ids["wallet_id"])
    before_entries = svc_db.execute(text("SELECT COUNT(*) FROM ledger_entries")).scalar_one()
    overlong = "X" * 101

    with pytest.raises(ValueError, match="100"):
        service.inquire_bill(svc_db, service_id=ids["electro_service_id"], account_ref=overlong)
    with pytest.raises(ValueError, match="100"):
        service.prepare_payment(
            svc_db,
            customer_id=ids["customer_id"],
            service_id=ids["electro_service_id"],
            account_ref=overlong,
            bill_amount=Decimal("20.00"),
            idempotency_key="too-long-ref",
        )

    assert repository.get_payment_by_idempotency_key(svc_db, ids["customer_id"], "too-long-ref") is None
    assert get_balances(svc_db, ids["wallet_id"]) == before_balances
    assert svc_db.execute(text("SELECT COUNT(*) FROM ledger_entries")).scalar_one() == before_entries


@pytest.mark.parametrize(
    "bad_amount",
    [
        Decimal("100.123"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        100.50,
        "100.00",
        None,
    ],
)
def test_inquire_bill_validates_amount_precision_and_types(svc_db, bad_amount):
    ids = _seed_catalog_and_users(svc_db)
    adapter = FakeBillerAdapter(inquiry_amount=Decimal("100.00"))
    adapter.inquire = lambda _: BillInquiry(amount_due=bad_amount)  # type: ignore[method-assign]
    service, _ = _make_service({"electroco": adapter})

    with pytest.raises(InvalidPaymentAmountError):
        service.inquire_bill(svc_db, service_id=ids["electro_service_id"], account_ref="MTR-1")


def test_inquire_bill_maps_malformed_adapter_responses_and_preserves_programming_errors(svc_db):
    ids = _seed_catalog_and_users(svc_db)
    # Add AquaCo service so XML adapter paths are tested with real AquaCoAdapter.
    aqua_id = svc_db.execute(
        text("INSERT INTO billers (name) VALUES ('AquaCo') RETURNING biller_id")
    ).scalar_one()
    aqua_service_id = svc_db.execute(
        text(
            "INSERT INTO services (biller_id, name, min_amount, max_amount) "
            "VALUES (:b, 'Water', 5.00, 10000.00) RETURNING service_id"
        ),
        {"b": aqua_id},
    ).scalar_one()
    svc_db.execute(
        text("INSERT INTO fee_rules (service_id, fee_type, fixed_amount) VALUES (:s, 'FIXED', 2.50)"),
        {"s": aqua_service_id},
    )
    svc_db.commit()

    bad_json_payloads = [
        httpx.Response(200, content=b"not-json"),
        httpx.Response(200, json={"wrong_field": "100.00"}),
        httpx.Response(200, json={"amount_due": "not-a-number"}),
        httpx.Response(200, json=["unexpected-list"]),
    ]
    for resp in bad_json_payloads:
        electro = ElectroCoAdapter(
            base_url="http://electro.test",
            transport=httpx.MockTransport(lambda _, r=resp: r),
        )
        svc, _ = _make_service({"electroco": electro})
        with pytest.raises(ServiceUnavailableError):
            svc.inquire_bill(svc_db, service_id=ids["electro_service_id"], account_ref="MTR-1")

    bad_xml_payloads = [
        httpx.Response(200, text="<broken"),
        httpx.Response(200, text="<Bill><Other>1</Other></Bill>"),
        httpx.Response(200, text="<Bill><AmountDue>abc</AmountDue></Bill>"),
    ]
    for resp in bad_xml_payloads:
        aqua = AquaCoAdapter(
            base_url="http://aqua.test",
            transport=httpx.MockTransport(lambda _, r=resp: r),
        )
        svc, _ = _make_service({"aquaco": aqua})
        with pytest.raises(ServiceUnavailableError):
            svc.inquire_bill(svc_db, service_id=aqua_service_id, account_ref="ACC-1")

    # Genuine programming bugs must not be masked as ServiceUnavailableError.
    buggy_adapter = FakeBillerAdapter(inquiry_exception=RuntimeError("unexpected code bug"))
    buggy_svc, _ = _make_service({"electroco": buggy_adapter})
    with pytest.raises(RuntimeError, match="unexpected code bug"):
        buggy_svc.inquire_bill(svc_db, service_id=ids["electro_service_id"], account_ref="MTR-1")


def test_apply_biller_outcome_locks_wallets_in_deterministic_ascending_order(svc_db):
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    # Seed a third wallet with ID > agent_wallet_id to test customer_wallet_id > agent_wallet_id.
    cust2_id = svc_db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash, account_type, "
            "verification_level, status) "
            "VALUES ('Nadia', '01000000009', 'hash', 'CUSTOMER', 'BASIC', 'ACTIVE') "
            "RETURNING customer_id"
        )
    ).scalar_one()
    cust2_wallet_id = svc_db.execute(
        text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
        {"c": cust2_id},
    ).scalar_one()
    add_entry(svc_db, cust2_wallet_id, "TOP_UP", Decimal("500.00"))
    svc_db.commit()

    assert ids["wallet_id"] < ids["agent_wallet_id"] < cust2_wallet_id

    service, _ = _make_service({"electroco": FakeBillerAdapter()})

    p_asc = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-ASC",
        bill_amount=Decimal("100.00"),
        idempotency_key="lock-asc",
        agent_id=ids["agent_id"],
    )
    p_desc = service.prepare_payment(
        svc_db,
        customer_id=cust2_id,
        service_id=ids["electro_service_id"],
        account_ref="MTR-DESC",
        bill_amount=Decimal("100.00"),
        idempotency_key="lock-desc",
        agent_id=ids["agent_id"],
    )
    svc_db.commit()

    engine = svc_db.get_bind()
    observed_wallet_locks: list[int] = []
    seen_ledger_insert = {"value": False}
    locks_before_insert: list[int] = []

    def _capture_sql(_conn, _cursor, statement, parameters, _context, _executemany):
        normalized_sql = " ".join(statement.split())
        if "INSERT INTO ledger_entries" in normalized_sql:
            seen_ledger_insert["value"] = True
        if "FROM wallets WHERE" in normalized_sql:
            if isinstance(parameters, dict) and "wallet_id_1" in parameters:
                wid = parameters["wallet_id_1"]
            elif isinstance(parameters, dict) and "wallet_id" in parameters:
                wid = parameters["wallet_id"]
            elif isinstance(parameters, (tuple, list)) and parameters:
                wid = parameters[0]
            else:
                return
            observed_wallet_locks.append(int(wid))
            if not seen_ledger_insert["value"]:
                locks_before_insert.append(int(wid))

    event.listen(engine, "before_cursor_execute", _capture_sql)
    try:
        # Case 1: customer_wallet_id < agent_wallet_id -> pre-locks (1, 2) before charge_funds (1).
        service.apply_biller_outcome(
            svc_db, p_asc.result.reference, BillerResult(Outcome.CONFIRMED, biller_reference="E-1")
        )
        svc_db.commit()
        assert locks_before_insert == [
            ids["wallet_id"],
            ids["agent_wallet_id"],
            ids["wallet_id"],
        ]

        # Case 2: customer_wallet_id > agent_wallet_id -> STILL pre-locks (2, 3) before charge_funds (3).
        observed_wallet_locks.clear()
        locks_before_insert.clear()
        seen_ledger_insert["value"] = False

        service.apply_biller_outcome(
            svc_db, p_desc.result.reference, BillerResult(Outcome.CONFIRMED, biller_reference="E-2")
        )
        svc_db.commit()
        assert locks_before_insert == [
            ids["agent_wallet_id"],
            cust2_wallet_id,
            cust2_wallet_id,
        ]
    finally:
        event.remove(engine, "before_cursor_execute", _capture_sql)

    assert get_balances(svc_db, ids["wallet_id"]) == (Decimal("397.50"), Decimal("0.00"))
    assert get_balances(svc_db, cust2_wallet_id) == (Decimal("397.50"), Decimal("0.00"))
    assert get_balances(svc_db, ids["agent_wallet_id"]) == (Decimal("2.00"), Decimal("0.00"))


def test_payment_unknown_event_includes_lowercase_biller_code_and_passes_reconciliation_worker(
    svc_db,
):
    import json

    from workers.reconciliation_worker import handle_event

    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("200.00"))
    adapter = FakeBillerAdapter(pay_exception=RuntimeError("socket timeout"))
    service, events = _make_service({"electroco": adapter})

    prep = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-CODE-1",
        bill_amount=Decimal("100.00"),
        idempotency_key="biller-code-1",
    )
    svc_db.commit()

    res = service.call_biller(
        biller_code=prep.biller_code,
        reference=prep.result.reference,
        bill_amount=prep.result.bill_amount,
    )
    settled, event = service.settle_payment(svc_db, prep.result.reference, res)
    svc_db.commit()
    service.publish_event_safely(event)

    assert settled.state == PaymentState.UNKNOWN
    assert events[-1]["biller"] == "ElectroCo"
    assert events[-1]["biller_code"] == "electroco"

    # Reset existing retries to simulate broker delivery into reconciliation_worker cleanly.
    svc_db.execute(
        text("DELETE FROM retry_attempts WHERE payment_id = :p"),
        {"p": settled.payment_id},
    )
    outcome = handle_event(
        svc_db,
        json.dumps(events[-1]).encode("utf-8"),
        datetime(2026, 12, 15, 12, 5, tzinfo=UTC),
    )
    assert outcome == "scheduled"


def test_prepare_payment_uses_configured_velocity_window_from_env(svc_db, monkeypatch):
    monkeypatch.setenv("PAYMENT_VELOCITY_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("PAYMENT_VELOCITY_WINDOW_SECONDS", "120")
    monkeypatch.setenv("PAYMENT_VELOCITY_BLOCK_MINUTES", "15")

    now = datetime(2026, 12, 15, 12, 5, tzinfo=UTC)
    ids = _seed_catalog_and_users(svc_db, wallet_balance=Decimal("500.00"))
    adapter = FakeBillerAdapter(pay_result=BillerResult(Outcome.CONFIRMED, biller_reference="E-V"))
    service, _ = _make_service({"electroco": adapter}, now=now)

    for idx, seconds_ago in enumerate((90, 80), start=1):
        repository.create_payment(
            svc_db,
            reference=f"PL-ENV-{idx}",
            idempotency_key=f"env-vel-{idx}",
            customer_id=ids["customer_id"],
            wallet_id=ids["wallet_id"],
            biller_id=ids["electro_id"],
            service_id=ids["electro_service_id"],
            account_ref="MTR-1",
            bill_amount=Decimal("20.00"),
            fee_amount=Decimal("2.50"),
            total_amount=Decimal("22.50"),
            state=PaymentState.COMPLETED,
            created_at=now - timedelta(seconds=seconds_ago),
        )
    svc_db.commit()

    prepared = service.prepare_payment(
        svc_db,
        customer_id=ids["customer_id"],
        service_id=ids["electro_service_id"],
        account_ref="MTR-1",
        bill_amount=Decimal("20.00"),
        idempotency_key="env-vel-3",
    )
    svc_db.commit()

    assert prepared.result.state == PaymentState.REJECTED
    assert "2 payments in 120 seconds" in (prepared.result.reason or "")
    profile = repository.get_customer_fraud_profile(svc_db, ids["customer_id"])
    assert profile is not None
    assert profile.blocked_until == now + timedelta(minutes=15)
