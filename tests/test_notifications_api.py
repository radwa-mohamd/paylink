import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.notifications.service import NotificationService


@pytest.fixture
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    yield TestClient(app)
    app.dependency_overrides.clear()


def event(event_id="api-1"):
    return {
        "event_id": event_id,
        "event_type": "payment.failed",
        "payment_id": 4242,
        "customer_id": 9,
        "biller": "AquaCo",
        "reason": "Account closed",
    }


def test_get_notification_by_id(client, db):
    created = NotificationService().create_for_payment_event(db, event())[0]

    response = client.get(f"/notifications/{created.notification_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["payment_id"] == 4242
    assert body["channel"] == "SMS"
    assert body["status"] == "PENDING"
    assert "Account closed" in body["message"]


def test_unknown_notification_returns_404(client):
    response = client.get("/notifications/999999999")

    assert response.status_code == 404


def test_list_notifications_of_a_payment_in_order(client, db):
    completed = {**event(), "event_type": "payment.completed"}
    NotificationService().create_for_payment_event(db, completed)

    response = client.get("/notifications/payment/4242")

    assert response.status_code == 200
    items = response.json()
    assert [item["channel"] for item in items] == ["SMS", "PUSH"]
    assert items[0]["notification_id"] < items[1]["notification_id"]


def test_payment_without_notifications_returns_an_empty_list(client):
    assert client.get("/notifications/payment/123456789").json() == []