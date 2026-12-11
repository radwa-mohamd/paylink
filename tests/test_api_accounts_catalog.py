from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import SessionLocal
from app.main import app

client = TestClient(app)

PHONE = "01099990001"
BILLER = "TestBiller"

WALLET_OF_TEST_CUSTOMER = (
    "SELECT w.wallet_id FROM wallets w JOIN customers c "
    "ON c.customer_id = w.customer_id WHERE c.phone = :phone"
)


def _cleanup():
    session = SessionLocal()
    phone = {"phone": PHONE}
    name = {"name": BILLER}
    session.execute(
        text(f"DELETE FROM top_ups WHERE wallet_id IN ({WALLET_OF_TEST_CUSTOMER})"), phone
    )
    session.execute(
        text(f"DELETE FROM ledger_entries WHERE wallet_id IN ({WALLET_OF_TEST_CUSTOMER})"),
        phone,
    )
    session.execute(
        text(
            "DELETE FROM wallets WHERE customer_id IN "
            "(SELECT customer_id FROM customers WHERE phone = :phone)"
        ),
        phone,
    )
    session.execute(text("DELETE FROM customers WHERE phone = :phone"), phone)
    session.execute(
        text(
            "DELETE FROM service_input_fields WHERE service_id IN "
            "(SELECT s.service_id FROM services s JOIN billers b "
            "ON b.biller_id = s.biller_id WHERE b.name = :name)"
        ),
        name,
    )
    session.execute(
        text(
            "DELETE FROM services WHERE biller_id IN "
            "(SELECT biller_id FROM billers WHERE name = :name)"
        ),
        name,
    )
    session.execute(text("DELETE FROM billers WHERE name = :name"), name)
    session.commit()
    session.close()


@pytest.fixture(autouse=True)
def clean_database():
    _cleanup()
    yield
    _cleanup()


def _register():
    return client.post(
        "/customers", json={"name": "Sara", "phone": PHONE, "password": "secret123"}
    )


def test_register_creates_a_basic_customer_with_an_empty_wallet():
    response = _register()
    assert response.status_code == 201
    body = response.json()
    assert body["verification_level"] == "BASIC"

    balance = client.get(f"/wallets/{body['wallet_id']}/balance").json()
    assert Decimal(balance["available"]) == Decimal("0")
    assert Decimal(balance["held"]) == Decimal("0")


def test_register_rejects_a_duplicate_phone_number():
    assert _register().status_code == 201
    assert _register().status_code == 409


def test_top_up_increases_the_available_balance_and_shows_in_history():
    wallet_id = _register().json()["wallet_id"]
    response = client.post(
        f"/wallets/{wallet_id}/top-ups", json={"method": "CARD", "amount": "500.00"}
    )
    assert response.status_code == 201
    assert Decimal(response.json()["available"]) == Decimal("500.00")

    history = client.get(f"/wallets/{wallet_id}/transactions").json()
    assert len(history) == 1
    assert history[0]["entry_type"] == "TOP_UP"


def test_top_up_of_zero_is_rejected_and_the_balance_does_not_change():
    wallet_id = _register().json()["wallet_id"]
    response = client.post(
        f"/wallets/{wallet_id}/top-ups", json={"method": "CARD", "amount": "0"}
    )
    assert response.status_code == 422

    balance = client.get(f"/wallets/{wallet_id}/balance").json()
    assert Decimal(balance["available"]) == Decimal("0")


def test_upgrade_to_verified_raises_the_daily_limit():
    customer_id = _register().json()["customer_id"]
    response = client.post(f"/customers/{customer_id}/upgrade")
    assert response.status_code == 200
    assert response.json()["verification_level"] == "VERIFIED"
    assert Decimal(response.json()["daily_limit"]) == Decimal("30000.00")


def test_new_biller_appears_in_the_catalog_without_changing_other_modules():
    # Hard case 8: a new biller is only data, no code change.
    biller = client.post("/admin/billers", json={"name": BILLER})
    assert biller.status_code == 201
    biller_id = biller.json()["biller_id"]

    service = client.post(
        f"/admin/billers/{biller_id}/services",
        json={
            "name": "Gas",
            "min_amount": "5.00",
            "max_amount": "10000.00",
            "input_fields": [{"field_name": "customer number"}],
        },
    )
    assert service.status_code == 201

    listed = [b for b in client.get("/billers").json() if b["name"] == BILLER]
    assert len(listed) == 1
    field = listed[0]["services"][0]["input_fields"][0]
    assert field["field_name"] == "customer number"


def test_disabled_biller_is_hidden_from_customers():
    biller_id = client.post("/admin/billers", json={"name": BILLER}).json()["biller_id"]
    response = client.patch(f"/admin/billers/{biller_id}", json={"is_active": False})
    assert response.status_code == 200

    names = [b["name"] for b in client.get("/billers").json()]
    assert BILLER not in names