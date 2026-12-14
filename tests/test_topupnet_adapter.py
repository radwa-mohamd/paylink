from decimal import Decimal

import httpx
import pytest

from app.billers.base import InquiryNotSupported, Outcome
from app.billers.topupnet import TopUpNetAdapter


def make_adapter(handler):
    return TopUpNetAdapter(
        base_url="http://topupnet",
        callback_url="http://paylink/callbacks/topupnet",
        timeout_seconds=10,
        transport=httpx.MockTransport(handler),
    )


def test_accepted_answer_means_the_result_comes_later():
    seen = {}

    def handler(request):
        seen["body"] = request.read().decode()
        return httpx.Response(202, json={"status": "accepted"})

    result = make_adapter(handler).pay("PL-3001", Decimal("50.00"))

    assert result.outcome == Outcome.ACCEPTED
    assert "http://paylink/callbacks/topupnet" in seen["body"]


def test_rejected_request_is_a_refusal():
    def handler(request):
        return httpx.Response(422, json={"status": "rejected", "error": "BAD_NUMBER"})

    result = make_adapter(handler).pay("PL-3002", Decimal("50.00"))

    assert result.outcome == Outcome.REFUSED
    assert result.reason_code == "BAD_NUMBER"


def test_timeout_gives_no_answer():
    def handler(request):
        raise httpx.ReadTimeout("too slow", request=request)

    assert make_adapter(handler).pay("PL-3003", Decimal("50.00")).outcome == Outcome.NO_ANSWER


@pytest.mark.parametrize(
    "status, expected",
    [("success", Outcome.CONFIRMED), ("failed", Outcome.REFUSED), ("pending", Outcome.ACCEPTED)],
)
def test_status_query_maps_the_three_answers(status, expected):
    def handler(request):
        return httpx.Response(200, json={"status": status})

    assert make_adapter(handler).query_status("PL-3004").outcome == expected


def test_there_is_no_bill_inquiry_for_top_ups():
    with pytest.raises(InquiryNotSupported):
        make_adapter(lambda request: httpx.Response(200)).inquire("01000000000")
