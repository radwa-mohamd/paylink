from app.messaging.publisher import SUPPORTED_EVENT_TYPES as PUBLISHER_TYPES
from app.notifications.service import NotificationService
from app.notifications.templates import payment_refunded


class FakeProvider:
    def __init__(self):
        self.sent = []

    def send(self, recipient, message):
        self.sent.append((recipient, message))
        return True


def make_refund_event():
    return {
        "event_id": "refund-event-001",
        "event_type": "payment.refunded",
        "payment_id": 3001,
        "customer_id": 4001,
        "amount": "120.00",
        "biller": "ElectroCo",
        "reference": "REF-3001",
    }


def test_refund_message_has_amount_biller_and_wallet():
    message = payment_refunded("120.00", "ElectroCo", "REF-3001")

    assert "120.00" in message
    assert "ElectroCo" in message
    assert "wallet" in message
    assert "REF-3001" in message


def test_publisher_accepts_refund_events():
    assert "payment.refunded" in PUBLISHER_TYPES


def test_refund_event_creates_one_sms_only(db):
    service = NotificationService()

    notifications = service.create_for_payment_event(db, make_refund_event())

    assert len(notifications) == 1
    assert notifications[0].channel == "SMS"
    assert "returned to your wallet" in notifications[0].message


def test_refund_sms_is_delivered(db):
    sms = FakeProvider()
    service = NotificationService(sms=sms, push=FakeProvider())

    notifications = service.process_event(
        db, make_refund_event(), {"SMS": "01000000001"}
    )

    assert notifications[0].status == "SENT"
    assert sms.sent[0][0] == "01000000001"