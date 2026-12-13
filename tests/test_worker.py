import json

import pytest

from app.notifications.models import Notification
from app.notifications.observer import EventBus, PaymentEventObserver
from app.notifications.service import NotificationService
from workers import notifications_worker as worker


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
    delivery_tag = 7


class Provider:
    def __init__(self, fails=False):
        self.fails = fails

    def send(self, recipient, message):
        if self.fails:
            raise RuntimeError("SMS provider is down")
        return True


def body(event_type="payment.completed", **extra):
    event = {
        "event_id": "w-1",
        "event_type": event_type,
        "payment_id": 77,
        "customer_id": 8,
        "amount": "100.00",
        "fee": "2.00",
        "biller": "ElectroCo",
        "phone": "01000000001",
        "device_token": "token-1",
        **extra,
    }
    return json.dumps(event).encode()


@pytest.fixture
def worker_db(db, monkeypatch):
    monkeypatch.setattr(worker, "SessionLocal", lambda: SessionProxy(db))
    return db


def bus_with(sms):
    service = NotificationService(sms=sms, push=Provider(), retry_delay_seconds=0)
    bus = EventBus()
    bus.subscribe(PaymentEventObserver(service))
    return bus


def test_worker_turns_an_event_into_sent_notifications(worker_db):
    worker.process_event(body(), bus_with(Provider()))

    rows = worker_db.query(Notification).filter_by(event_id="w-1").all()
    assert {(row.channel, row.status) for row in rows} == {("SMS", "SENT"), ("PUSH", "SENT")}


def test_hard_case_5_sms_provider_down_payment_event_is_still_handled(worker_db):
    """The payment completes; the SMS is retried and finally marked undelivered."""
    channel = FakeChannel()
    original = worker._bus
    worker._bus = bus_with(Provider(fails=True))
    try:
        handled = worker.handle_message(channel, Method(), None, body())
    finally:
        worker._bus = original

    sms = worker_db.query(Notification).filter_by(event_id="w-1", channel="SMS").one()
    push = worker_db.query(Notification).filter_by(event_id="w-1", channel="PUSH").one()
    assert handled is True
    assert channel.acked == [7] and channel.nacked == []
    assert sms.status == "UNDELIVERED"
    assert sms.attempts == 4
    assert push.status == "SENT"


def test_missing_phone_marks_the_sms_undelivered(worker_db):
    worker.process_event(body(phone=""), bus_with(Provider()))

    sms = worker_db.query(Notification).filter_by(event_id="w-1", channel="SMS").one()
    assert sms.status == "UNDELIVERED"
    assert sms.last_error == "Recipient is missing"


def test_unreadable_message_is_rejected_without_requeue(worker_db):
    channel = FakeChannel()

    handled = worker.handle_message(channel, Method(), None, b"not json")

    assert handled is False
    assert channel.nacked == [(7, False)]
    assert channel.acked == []


def test_unsupported_event_is_rejected_without_requeue(worker_db):
    channel = FakeChannel()

    handled = worker.handle_message(channel, Method(), None, body("payment.exploded"))

    assert handled is False
    assert channel.nacked == [(7, False)]


def test_duplicate_delivery_of_the_same_event_creates_no_duplicates(worker_db):
    bus = bus_with(Provider())

    worker.process_event(body(), bus)
    worker.process_event(body(), bus)

    assert worker_db.query(Notification).filter_by(event_id="w-1").count() == 2