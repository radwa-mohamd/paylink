from decimal import Decimal

import httpx

from app.billers.base import Outcome
from app.billers.electroco import ElectroCoAdapter


def make_adapter(handler, timeout_seconds=10):
    return ElectroCoAdapter(
        base_url="http://electroco",
        timeout_seconds=timeout_seconds,
        transport=httpx.MockTransport(handler),
    )


def test_paid_answer_is_a_confirmation():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = request.read().decode()
        return httpx.Response(200, json={"status": "paid"})

    result = make_adapter(handler).pay("PL-1001", Decimal("350.00"))

    assert result.outcome == Outcome.CONFIRMED
    assert seen["url"] == "http://electroco/payments"
    assert "PL-1001" in seen["body"]
    assert "350.00" in seen["body"]


def test_slow_electroco_gives_no_answer():
    """Hard case 2, adapter side: ElectroCo takes 12 s, the limit is 10 s."""

    def handler(request):
        raise httpx.ReadTimeout("ElectroCo answered after 12 seconds", request=request)

    result = make_adapter(handler).pay("PL-1002", Decimal("350.00"))

    assert result.outcome == Outcome.NO_ANSWER


def test_timeout_comes_from_configuration():
    adapter = make_adapter(lambda request: httpx.Response(200, json={"status": "paid"}), 10)

    assert adapter.timeout_seconds == 10


def test_biller_server_error_is_no_answer_not_a_refusal():
    """A 500 tells us nothing about the payment, so it must never look like a refusal."""
    result = make_adapter(lambda request: httpx.Response(500, text="oops")).pay(
        "PL-1003", Decimal("350.00")
    )

    assert result.outcome == Outcome.NO_ANSWER


def test_connection_refused_is_no_answer():
    def handler(request):
        raise httpx.ConnectError("biller is down", request=request)

    assert make_adapter(handler).pay("PL-1004", Decimal("350.00")).outcome == Outcome.NO_ANSWER
