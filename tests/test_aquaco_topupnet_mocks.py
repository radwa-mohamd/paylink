import json
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from app.billers.aquaco import AquaCoAdapter
from app.billers.base import Outcome
from app.billers.callbacks import sign
from app.mocks import aquaco, topupnet

aquaco_client = TestClient(aquaco.app)
topupnet_client = TestClient(topupnet.app)


@pytest.fixture(autouse=True)
def fast_aquaco():
    aquaco.state.update({"delay_seconds": 0, "bill_amount": "120.00", "error_code": None})
    aquaco.payments.clear()
    topupnet.topups.clear()


def pay_xml(reference, amount):
    return (
        f"<PaymentRequest><Reference>{reference}</Reference>"
        f"<Amount>{amount}</Amount></PaymentRequest>"
    )


def test_aquaco_mock_answers_a_bill_inquiry():
    response = aquaco_client.get("/bill", params={"account": "A1"})

    assert "<AmountDue>120.00</AmountDue>" in response.text


def test_aquaco_mock_rejects_a_payment_above_the_bill():
    response = aquaco_client.post("/payments", content=pay_xml("A-1", "500.00"))

    assert "<ErrorCode>AQ-102</ErrorCode>" in response.text


def test_aquaco_mock_can_be_told_to_fail_with_a_code():
    aquaco_client.post("/_control", json={"error_code": "AQ-103"})

    assert "AQ-103" in aquaco_client.post("/payments", content=pay_xml("A-2", "10.00")).text


def test_aquaco_mock_remembers_a_paid_reference():
    aquaco_client.post("/payments", content=pay_xml("A-3", "10.00"))

    assert "<Status>OK</Status>" in aquaco_client.get("/payments/A-3").text
    assert "AQ-101" in aquaco_client.get("/payments/UNKNOWN").text


def test_the_aquaco_adapter_understands_its_mock():
    client = TestClient(aquaco.app)

    def handler(request):
        response = client.request(
            request.method, request.url.raw_path.decode(), content=request.read()
        )
        return httpx.Response(response.status_code, content=response.content)

    adapter = AquaCoAdapter("http://aquaco", transport=httpx.MockTransport(handler))

    assert adapter.pay("A-4", Decimal("100.00")).outcome == Outcome.CONFIRMED
    assert adapter.pay("A-5", Decimal("500.00")).reason_code == "AMOUNT_ABOVE_BILL"


def test_topupnet_mock_accepts_first_and_answers_later():
    created = topupnet_client.post(
        "/topups", json={"reference": "T-1", "amount": "50.00", "callback_url": "http://x/cb"}
    )

    assert created.status_code == 202
    assert topupnet_client.get("/topups/T-1").json() == {"status": "pending"}


def test_topupnet_mock_rejects_an_empty_reference():
    response = topupnet_client.post(
        "/topups", json={"reference": " ", "amount": "50.00", "callback_url": "http://x/cb"}
    )

    assert response.status_code == 422


def test_topupnet_mock_sends_the_callback_twice_when_told_to(monkeypatch):
    """This is how the demo reproduces hard case 6."""
    sent = []

    def fake_post(url, content, headers):
        sent.append((url, content, headers))

        class Response:
            status_code = 200

        return Response()

    monkeypatch.setattr(topupnet.httpx, "post", fake_post)
    monkeypatch.setenv("TOPUPNET_CALLBACK_SECRET", "demo-secret")
    topupnet_client.post(
        "/topups", json={"reference": "T-2", "amount": "50.00", "callback_url": "http://app/cb"}
    )

    result = topupnet_client.post(
        "/_control/send-callback", json={"reference": "T-2", "status": "success", "times": 2}
    )

    assert result.json() == {"sent": [200, 200]}
    assert [url for url, _, _ in sent] == ["http://app/cb", "http://app/cb"]
    url, content, headers = sent[0]
    assert json.loads(content) == {"reference": "T-2", "status": "success"}
    assert headers["x-signature"] == sign("demo-secret", content)
