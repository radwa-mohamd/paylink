import time

from fastapi.testclient import TestClient

from app.billers.electroco import sign_v2
from app.mocks import electroco as mock

client = TestClient(mock.app)


def signed(method, target, body=""):
    timestamp = str(int(time.time()))
    return {"x-timestamp": timestamp, "x-signature": sign_v2(mock.SECRET, timestamp, method, target, body)}


def test_v2_payment_with_a_valid_signature_is_accepted():
    body = '{"transaction_ref": "M-1", "amount_piasters": 1000}'
    response = client.post(
        "/v2/payments", content=body, headers=signed("POST", "/v2/payments", body)
    )

    assert response.status_code == 200
    assert response.json()["result"] == "SUCCESS"


def test_v2_payment_without_a_signature_is_refused():
    response = client.post("/v2/payments", json={"transaction_ref": "M-2", "amount_piasters": 1000})

    assert response.status_code == 401


def test_v2_payment_with_a_wrong_signature_is_refused():
    body = '{"transaction_ref": "M-3", "amount_piasters": 1000}'
    headers = {"x-timestamp": str(int(time.time())), "x-signature": "forged"}

    assert client.post("/v2/payments", content=body, headers=headers).status_code == 401


def test_v1_routes_still_work():
    assert client.get("/bills", params={"meter_number": "1"}).json()["amount_due"] == "350.00"
