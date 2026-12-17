"""ElectroCo API v2 (change request): new field names, piasters, signed requests.

Only app/billers/electroco.py (plus the mock and configuration) changes.
The BillerAdapter interface and every other module stay as they are.
"""
import hashlib
import hmac
import json
from decimal import Decimal

import httpx
import pytest

from app.billers.base import BillerAdapter, Outcome
from app.billers.electroco import ElectroCoAdapter
from app.billers.factory import BillerAdapterFactory, load_config

SECRET = "v2-secret"


def v2_adapter(handler, secret=SECRET):
    return ElectroCoAdapter(
        base_url="http://electroco",
        timeout_seconds=10,
        transport=httpx.MockTransport(handler),
        api_version=2,
        secret=secret,
    )


def expected_signature(timestamp, method, target, body):
    message = "\n".join([timestamp, method, target, body])
    return hmac.new(SECRET.encode(), message.encode(), hashlib.sha256).hexdigest()


def test_v2_request_uses_new_names_piasters_and_a_valid_signature():
    seen = {}

    def handler(request):
        seen["path"] = request.url.raw_path.decode()
        seen["body"] = request.read().decode()
        seen["headers"] = request.headers
        return httpx.Response(200, json={"result": "SUCCESS", "transaction_id": "EC-1"})

    result = v2_adapter(handler).pay("PL-1001", Decimal("350.00"))

    assert result.outcome == Outcome.CONFIRMED
    assert result.biller_reference == "EC-1"
    assert seen["path"] == "/v2/payments"
    assert json.loads(seen["body"]) == {"transaction_ref": "PL-1001", "amount_piasters": 35000}
    timestamp = seen["headers"]["x-timestamp"]
    assert seen["headers"]["x-signature"] == expected_signature(
        timestamp, "POST", "/v2/payments", seen["body"]
    )


@pytest.mark.parametrize(
    "amount, piasters", [("5.00", 500), ("350.00", 35000), ("1234.56", 123456), ("10.5", 1050)]
)
def test_amounts_are_converted_to_piasters_exactly(amount, piasters):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.read())
        return httpx.Response(200, json={"result": "SUCCESS"})

    v2_adapter(handler).pay("PL-1", Decimal(amount))

    assert seen["body"]["amount_piasters"] == piasters
    assert isinstance(seen["body"]["amount_piasters"], int)


def test_an_amount_with_a_fraction_of_a_piaster_is_refused_not_rounded():
    with pytest.raises(ValueError):
        v2_adapter(lambda request: httpx.Response(200)).pay("PL-1", Decimal("350.005"))


def test_failed_result_keeps_the_error_code():
    def handler(request):
        return httpx.Response(422, json={"result": "FAILED", "error_code": "E2_NO_FUNDS"})

    result = v2_adapter(handler).pay("PL-1", Decimal("50.00"))

    assert result.outcome == Outcome.REFUSED
    assert result.reason_code == "E2_NO_FUNDS"


def test_a_rejected_signature_is_a_refusal_with_its_own_reason():
    def handler(request):
        return httpx.Response(401, json={"result": "FAILED", "error_code": "BAD_SIGNATURE"})

    result = v2_adapter(handler).pay("PL-1", Decimal("50.00"))

    assert result.outcome == Outcome.REFUSED
    assert result.reason_code == "ELECTROCO_AUTH_FAILED"


def test_inquiry_reads_piasters_and_returns_pounds():
    seen = {}

    def handler(request):
        seen["target"] = request.url.raw_path.decode()
        seen["signature"] = request.headers["x-signature"]
        seen["timestamp"] = request.headers["x-timestamp"]
        return httpx.Response(200, json={"amount_due_piasters": 35050})

    inquiry = v2_adapter(handler).inquire("123456")

    assert inquiry.amount_due == Decimal("350.50")
    assert seen["target"] == "/v2/bills?meter=123456"
    assert seen["signature"] == expected_signature(seen["timestamp"], "GET", seen["target"], "")


def test_status_query_is_signed_and_mapped():
    def handler(request):
        assert request.url.raw_path.decode() == "/v2/payments/PL-9"
        assert request.headers["x-signature"]
        return httpx.Response(200, json={"result": "SUCCESS", "transaction_id": "EC-9"})

    assert v2_adapter(handler).query_status("PL-9").outcome == Outcome.CONFIRMED


def test_timeout_and_server_errors_are_still_no_answer():
    def slow(request):
        raise httpx.ReadTimeout("12 seconds", request=request)

    assert v2_adapter(slow).pay("PL-1", Decimal("50.00")).outcome == Outcome.NO_ANSWER
    broken = v2_adapter(lambda request: httpx.Response(503, text="down"))
    assert broken.pay("PL-1", Decimal("50.00")).outcome == Outcome.NO_ANSWER


def test_v2_needs_a_signing_secret():
    with pytest.raises(ValueError):
        ElectroCoAdapter(base_url="http://electroco", api_version=2, secret=None)


def test_unknown_api_version_is_refused_at_start():
    with pytest.raises(ValueError):
        ElectroCoAdapter(base_url="http://electroco", api_version=3, secret="x")


def test_v1_and_v2_give_the_same_answer_through_the_same_interface():
    """The rest of the system sees no difference between the two versions."""

    def v1_handler(request):
        return httpx.Response(200, json={"status": "paid", "id": "EC-1"})

    def v2_handler(request):
        return httpx.Response(200, json={"result": "SUCCESS", "transaction_id": "EC-1"})

    v1 = ElectroCoAdapter("http://e", transport=httpx.MockTransport(v1_handler))
    v2 = v2_adapter(v2_handler)

    assert isinstance(v1, BillerAdapter) and isinstance(v2, BillerAdapter)
    assert v1.pay("R", Decimal("5.00")) == v2.pay("R", Decimal("5.00"))


def test_the_version_is_switched_by_configuration_alone(monkeypatch):
    """Hard case 8 style: the factory and the other modules are not edited."""
    monkeypatch.setenv("ELECTROCO_API_VERSION", "2")
    monkeypatch.setenv("ELECTROCO_SECRET", SECRET)

    adapter = BillerAdapterFactory(load_config()).for_biller("electroco")

    assert adapter.api_version == 2


def test_default_is_still_v1(monkeypatch):
    monkeypatch.delenv("ELECTROCO_API_VERSION", raising=False)

    assert BillerAdapterFactory(load_config()).for_biller("electroco").api_version == 1
