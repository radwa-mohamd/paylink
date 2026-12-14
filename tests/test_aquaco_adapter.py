from decimal import Decimal

import httpx

from app.billers.aquaco import AquaCoAdapter
from app.billers.base import Outcome


def make_adapter(handler):
    return AquaCoAdapter(
        base_url="http://aquaco",
        timeout_seconds=10,
        transport=httpx.MockTransport(handler),
    )


def xml(body):
    return httpx.Response(200, content=body, headers={"content-type": "application/xml"})


def test_ok_answer_is_a_confirmation_and_request_is_xml():
    seen = {}

    def handler(request):
        seen["body"] = request.read().decode()
        return xml("<PaymentResponse><Status>OK</Status></PaymentResponse>")

    result = make_adapter(handler).pay("PL-2001", Decimal("120.00"))

    assert result.outcome == Outcome.CONFIRMED
    assert "<Reference>PL-2001</Reference>" in seen["body"]
    assert "<Amount>120.00</Amount>" in seen["body"]


def test_error_code_is_mapped_to_a_clear_reason():
    """Hard case 3, adapter side: AquaCo refuses with an error code."""

    def handler(request):
        return xml(
            "<PaymentResponse><Status>ERROR</Status>"
            "<ErrorCode>AQ-102</ErrorCode></PaymentResponse>"
        )

    result = make_adapter(handler).pay("PL-2002", Decimal("500.00"))

    assert result.outcome == Outcome.REFUSED
    assert result.reason_code == "AMOUNT_ABOVE_BILL"


def test_unknown_error_code_is_still_a_refusal():
    def handler(request):
        return xml(
            "<PaymentResponse><Status>ERROR</Status>"
            "<ErrorCode>AQ-999</ErrorCode></PaymentResponse>"
        )

    result = make_adapter(handler).pay("PL-2003", Decimal("10.00"))

    assert result.outcome == Outcome.REFUSED
    assert result.reason_code == "UNKNOWN_BILLER_ERROR"


def test_slow_aquaco_gives_no_answer():
    def handler(request):
        raise httpx.ReadTimeout("too slow", request=request)

    result = make_adapter(handler).pay("PL-2004", Decimal("10.00"))

    assert result.outcome == Outcome.NO_ANSWER


def test_inquiry_reads_the_amount_due():
    def handler(request):
        assert request.url.params["account"] == "ACC-9"
        return xml("<BillResponse><AmountDue>120.50</AmountDue></BillResponse>")

    inquiry = make_adapter(handler).inquire("ACC-9")

    assert inquiry.amount_due == Decimal("120.50")


def test_unreadable_answer_is_no_answer():
    result = make_adapter(lambda request: httpx.Response(200, text="<html>")).pay(
        "PL-2005", Decimal("10.00")
    )

    assert result.outcome == Outcome.NO_ANSWER
