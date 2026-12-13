from app.notifications.models import Notification
from app.notifications.service import NotificationService


class FakeProvider:
    def __init__(self, should_fail=False):
        self.should_fail = should_fail
        self.calls = 0

    def send(self, recipient, message):
        self.calls += 1

        if self.should_fail:
            raise RuntimeError("Provider unavailable")

        return True


def make_event(event_type="payment.completed"):
    return {
        "event_id": "test-event-001",
        "event_type": event_type,
        "payment_id": 1001,
        "customer_id": 2001,
        "amount": "250.00",
        "fee": "5.00",
        "biller": "Electricity",
        "reference": "REF-1001",
        "reason": "Payment declined",
    }


def test_completed_payment_creates_sms_and_push(db):
    service = NotificationService()

    notifications = service.create_for_payment_event(
        db, make_event()
    )

    assert len(notifications) == 2
    assert {n.channel for n in notifications} == {"SMS", "PUSH"}
    assert all(n.status == "PENDING" for n in notifications)


def test_failed_payment_creates_sms_only(db):
    service = NotificationService()

    notifications = service.create_for_payment_event(
        db, make_event("payment.failed")
    )

    assert len(notifications) == 1
    assert notifications[0].channel == "SMS"


def test_duplicate_event_does_not_create_duplicate_notifications(db):
    service = NotificationService()
    event = make_event()

    first = service.create_for_payment_event(db, event)
    second = service.create_for_payment_event(db, event)

    assert len(first) == 2
    assert len(second) == 2

    count = db.query(Notification).filter_by(
        event_id="test-event-001"
    ).count()

    assert count == 2


def test_successful_delivery(db):
    provider = FakeProvider()
    service = NotificationService(
        sms=provider,
        max_retries=3,
        retry_delay_seconds=0,
    )

    notification = service.create_for_payment_event(
        db, make_event()
    )[0]

    result = service.deliver(
        db, notification, "01000000000"
    )

    assert result.status == "SENT"
    assert result.attempts == 1
    assert provider.calls == 1


def test_failed_delivery_retries(db):
    provider = FakeProvider(should_fail=True)

    service = NotificationService(
        sms=provider,
        max_retries=3,
        retry_delay_seconds=0,
    )

    notification = service.create_for_payment_event(
        db, make_event()
    )[0]

    result = service.deliver(
        db, notification, "01000000000"
    )

    assert result.status == "UNDELIVERED"
    assert result.attempts == 4
    assert provider.calls == 4


def test_missing_recipient_marks_notification_undelivered(db):
    service = NotificationService()

    notification = service.create_for_payment_event(
        db, make_event()
    )[0]

    result = service.deliver(db, notification, "")

    assert result.status == "UNDELIVERED"
    assert result.last_error == "Recipient is missing"
    assert result.attempts == 0


def test_failed_payment_message_gives_the_reason(db):
    """Hard case 3: the customer gets an SMS with a clear reason."""
    service = NotificationService()
    event = make_event("payment.failed")
    event["reason"] = "AquaCo error E42: account closed"

    notification = service.create_for_payment_event(db, event)[0]

    assert notification.channel == "SMS"
    assert "AquaCo error E42: account closed" in notification.message


def test_unknown_payment_tells_the_customer_it_is_being_processed(db):
    """Hard case 2: ElectroCo is slow, the customer is told it is being processed."""
    service = NotificationService()

    notifications = service.create_for_payment_event(db, make_event("payment.unknown"))

    assert len(notifications) == 1
    assert notifications[0].channel == "SMS"
    assert "being processed" in notifications[0].message


def test_unsupported_event_type_is_rejected(db):
    service = NotificationService()

    try:
        service.create_for_payment_event(db, make_event("payment.exploded"))
    except ValueError as exc:
        assert "Unsupported event type" in str(exc)
    else:
        raise AssertionError("ValueError expected")


def test_negative_retry_configuration_is_rejected():
    try:
        NotificationService(max_retries=-1)
    except ValueError:
        return
    raise AssertionError("ValueError expected")


def test_provider_returning_false_counts_as_a_failed_attempt(db):
    class FalseProvider:
        def send(self, recipient, message):
            return False

    service = NotificationService(sms=FalseProvider(), max_retries=1, retry_delay_seconds=0)
    notification = service.create_for_payment_event(db, make_event())[0]

    result = service.deliver(db, notification, "01000000000")

    assert result.status == "UNDELIVERED"
    assert result.attempts == 2


def test_retry_waits_between_attempts(db):
    waits = []
    service = NotificationService(
        sms=FakeProvider(should_fail=True),
        max_retries=2,
        retry_delay_seconds=0.5,
        sleeper=waits.append,
    )
    notification = service.create_for_payment_event(db, make_event())[0]

    service.deliver(db, notification, "01000000000")

    assert waits == [0.5, 0.5]


def test_delivered_notification_is_not_sent_again(db):
    provider = FakeProvider()
    service = NotificationService(sms=provider, retry_delay_seconds=0)
    notification = service.create_for_payment_event(db, make_event())[0]

    service.deliver(db, notification, "01000000000")
    service.deliver(db, notification, "01000000000")

    assert provider.calls == 1


def test_mock_providers_send_and_reject_missing_recipient(capsys):
    from app.notifications.providers import MockPushProvider, MockSMSProvider

    MockSMSProvider().send("0100", "hello")
    MockPushProvider().send("token", "hello")
    out = capsys.readouterr().out
    assert "[MOCK SMS]" in out and "[MOCK PUSH]" in out

    for provider in (MockSMSProvider(), MockPushProvider()):
        try:
            provider.send("", "hello")
        except ValueError:
            continue
        raise AssertionError("ValueError expected")