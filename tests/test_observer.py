from app.notifications.models import Notification
from app.notifications.observer import EventBus, PaymentEventObserver
from app.notifications.service import NotificationService


class Recorder:
    def __init__(self):
        self.events = []

    def update(self, db, event, recipients):
        self.events.append(event["event_id"])
        return "ok"


class Broken:
    def update(self, db, event, recipients):
        raise RuntimeError("boom")


EVENT = {
    "event_id": "obs-1",
    "event_type": "payment.completed",
    "payment_id": 5,
    "customer_id": 6,
}


def test_bus_notifies_every_subscribed_observer():
    first, second = Recorder(), Recorder()
    bus = EventBus()
    bus.subscribe(first)
    bus.subscribe(second)

    results = bus.publish(None, EVENT, {})

    assert first.events == ["obs-1"]
    assert second.events == ["obs-1"]
    assert results == ["ok", "ok"]


def test_same_observer_is_subscribed_once_and_can_unsubscribe():
    observer = Recorder()
    bus = EventBus()
    bus.subscribe(observer)
    bus.subscribe(observer)
    bus.publish(None, EVENT, {})
    assert observer.events == ["obs-1"]

    bus.unsubscribe(observer)
    bus.unsubscribe(observer)
    bus.publish(None, EVENT, {})
    assert observer.events == ["obs-1"]


def test_one_failing_observer_does_not_stop_the_others():
    good = Recorder()
    bus = EventBus()
    bus.subscribe(Broken())
    bus.subscribe(good)

    try:
        bus.publish(None, EVENT, {})
    except RuntimeError:
        pass
    else:
        raise AssertionError("the error must still be reported")

    assert good.events == ["obs-1"]


def test_payment_observer_creates_and_delivers_notifications(db):
    class Provider:
        def send(self, recipient, message):
            return True

    service = NotificationService(sms=Provider(), push=Provider(), retry_delay_seconds=0)
    observer = PaymentEventObserver(service)

    observer.update(db, EVENT, {"SMS": "0100", "PUSH": "token"})

    sent = db.query(Notification).filter_by(event_id="obs-1", status="SENT").count()
    assert sent == 2


def test_payment_observer_builds_a_default_service():
    assert isinstance(PaymentEventObserver().service, NotificationService)