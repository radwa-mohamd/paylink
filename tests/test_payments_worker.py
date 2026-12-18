"""The payments worker applies a biller's late answer to the payment."""
import json
import uuid
from decimal import Decimal

import pytest

from app.billers.base import BillerResult, Outcome
from app.payments.service import PaymentService
from app.wallet.repository import get_balances
from tests.test_payments_api import FakeFactory, Setup
from workers.payments_worker import EventError, process_outcome


def event(reference, outcome, **extra):
    body = {"event_id": uuid.uuid4().hex, "event_type": "biller.outcome",
            "reference": reference, "outcome": outcome}
    body.update(extra)
    return json.dumps(body).encode()


@pytest.fixture
def unknown_payment(db):
    setup = Setup(db, BillerResult(Outcome.NO_ANSWER))
    published = []
    service = PaymentService(
        biller_factory=FakeFactory({setup.biller_name.lower(): setup.biller}),
        event_publisher=published.append,
        retry_scheduler=lambda *args: None,
    )
    prepared = service.prepare_payment(
        db, customer_id=setup.customer_id, service_id=setup.service_id,
        account_ref="MTR-1", bill_amount=Decimal("350.00"), idempotency_key="w-1",
    )
    service.settle_payment(db, prepared.result.reference, BillerResult(Outcome.NO_ANSWER))
    return setup, service, published, prepared.result.reference


def test_late_confirmation_completes_the_payment(db, unknown_payment):
    setup, service, published, reference = unknown_payment
    state = process_outcome(db, event(reference, "CONFIRMED", biller_reference="B-9"), service)
    assert state == "Completed"
    assert get_balances(db, setup.wallet_id) == (Decimal("147.50"), Decimal("0.00"))
    assert [e["event_type"] for e in published] == ["payment.completed"]


def test_late_refusal_releases_the_hold(db, unknown_payment):
    setup, service, published, reference = unknown_payment
    state = process_outcome(db, event(reference, "REFUSED", reason_code="NOT_RECEIVED"), service)
    assert state == "Refunded"
    assert get_balances(db, setup.wallet_id) == (Decimal("500.00"), Decimal("0.00"))
    assert published[0]["event_type"] == "payment.failed"


def test_hard_case_6_duplicate_outcome_is_ignored(db, unknown_payment):
    setup, service, published, reference = unknown_payment
    process_outcome(db, event(reference, "CONFIRMED"), service)
    process_outcome(db, event(reference, "CONFIRMED"), service)
    assert get_balances(db, setup.wallet_id) == (Decimal("147.50"), Decimal("0.00"))
    assert len(published) == 1


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        json.dumps({"event_type": "payment.completed"}).encode(),
        json.dumps({"event_type": "biller.outcome"}).encode(),
        json.dumps({"event_type": "biller.outcome", "reference": "R", "outcome": "MAYBE"}).encode(),
        json.dumps({"event_type": "biller.outcome", "reference": "PL-NOPE", "outcome": "CONFIRMED"}).encode(),
    ],
)
def test_bad_events_are_rejected(db, unknown_payment, body):
    _, service, _, _ = unknown_payment
    with pytest.raises(EventError):
        process_outcome(db, body, service)