import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.billers.base import BillerResult, Outcome
from tests.helpers import FakeOutcomePort
from workers import reconciliation_worker as worker

T0 = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


class SessionProxy:
    """Lets the worker use the test session without closing it."""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        pass


class FakeChannel:
    def __init__(self):
        self.acked, self.nacked = [], []

    def basic_ack(self, delivery_tag):
        self.acked.append(delivery_tag)

    def basic_nack(self, delivery_tag, requeue):
        self.nacked.append((delivery_tag, requeue))


class Method:
    delivery_tag = 3


class FakeAdapter:
    def __init__(self, outcome):
        self.outcome = outcome

    def query_status(self, reference):
        return BillerResult(self.outcome)


class FakeFactory:
    def __init__(self, adapter):
        self.adapter = adapter

    def for_biller(self, code):
        return self.adapter


def event(event_type="payment.unknown", **extra):
    return json.dumps(
        {
            "event_id": "e-1",
            "event_type": event_type,
            "payment_id": 501,
            "customer_id": 8,
            "reference": "PL-501",
            "biller_code": "electroco",
            **extra,
        }
    ).encode()


def attempts(db, payment_id=501):
    return db.execute(
        text("SELECT attempt_no, outcome FROM retry_attempts WHERE payment_id = :p ORDER BY 1"),
        {"p": payment_id},
    ).all()


@pytest.fixture
def worker_db(db, monkeypatch):
    monkeypatch.setattr(worker, "SessionLocal", lambda: SessionProxy(db))
    return db


def test_an_unknown_payment_gets_its_three_retries(db):
    assert worker.handle_event(db, event(), T0) == "scheduled"

    assert [a.attempt_no for a in attempts(db)] == [1, 2, 3]


def test_the_same_event_twice_schedules_once(db):
    worker.handle_event(db, event(), T0)

    assert worker.handle_event(db, event(), T0) == "already_scheduled"
    assert len(attempts(db)) == 3


@pytest.mark.parametrize("event_type", ["payment.completed", "payment.failed"])
def test_a_resolved_payment_stops_its_retries(db, event_type):
    worker.handle_event(db, event(), T0)

    assert worker.handle_event(db, event(event_type), T0 + timedelta(seconds=5)) == "cancelled"
    assert {a.outcome for a in attempts(db)} == {"SKIPPED"}


def test_other_events_are_ignored(db):
    assert worker.handle_event(db, event("payment.refunded"), T0) == "ignored"
    assert attempts(db) == []


@pytest.mark.parametrize("missing", ["reference", "biller_code", "payment_id"])
def test_an_unknown_event_without_what_we_need_is_an_error(db, missing):
    data = json.loads(event())
    del data[missing]

    with pytest.raises(worker.EventError, match=missing):
        worker.handle_event(db, json.dumps(data).encode(), T0)


def test_garbage_is_an_error(db):
    with pytest.raises(worker.EventError):
        worker.handle_event(db, b"not json", T0)


def test_a_handled_message_is_acknowledged(worker_db):
    channel = FakeChannel()

    assert worker.handle_message(channel, Method(), None, event()) is True

    assert channel.acked == [3] and channel.nacked == []
    assert len(attempts(worker_db)) == 3


def test_a_bad_message_is_rejected_without_requeue(worker_db):
    channel = FakeChannel()

    assert worker.handle_message(channel, Method(), None, b"{}") is False

    assert channel.nacked == [(3, False)] and channel.acked == []


def test_due_retries_report_their_answer_through_the_port(db):
    worker.handle_event(db, event(), T0)
    port = FakeOutcomePort()

    ran = worker.run_tick(db, T0 + timedelta(minutes=1), FakeFactory(FakeAdapter(Outcome.CONFIRMED)), port)

    assert ran == 1
    assert [(ref, r.outcome) for ref, r in port.calls] == [("PL-501", Outcome.CONFIRMED)]
