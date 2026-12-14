from decimal import Decimal
from xml.etree import ElementTree as ET

import httpx

from app.billers.base import BillerAdapter, BillerResult, BillInquiry, Outcome

# AquaCo error code -> PayLink reason code
ERROR_CODES = {
    "AQ-101": "BILL_NOT_FOUND",
    "AQ-102": "AMOUNT_ABOVE_BILL",
    "AQ-103": "ACCOUNT_SUSPENDED",
}


class AquaCoAdapter(BillerAdapter):
    """AquaCo: XML over HTTP, slow (2 to 4 s), its own field names and error codes."""

    def __init__(self, base_url: str, timeout_seconds: float = 10, transport=None):
        self.timeout_seconds = timeout_seconds
        self._client = httpx.Client(
            base_url=base_url,
            timeout=timeout_seconds,
            transport=transport,
        )

    def inquire(self, account_ref: str) -> BillInquiry:
        response = self._client.get("/bill", params={"account": account_ref})
        response.raise_for_status()
        amount = ET.fromstring(response.text).findtext("AmountDue")
        return BillInquiry(amount_due=Decimal(amount))

    def pay(self, reference: str, amount: Decimal) -> BillerResult:
        body = (
            "<PaymentRequest>"
            f"<Reference>{reference}</Reference>"
            f"<Amount>{amount}</Amount>"
            "</PaymentRequest>"
        )
        try:
            response = self._client.post(
                "/payments", content=body, headers={"content-type": "application/xml"}
            )
        except httpx.TransportError:
            return BillerResult(Outcome.NO_ANSWER)
        return self._to_result(response)

    def query_status(self, reference: str) -> BillerResult:
        try:
            response = self._client.get(f"/payments/{reference}")
        except httpx.TransportError:
            return BillerResult(Outcome.NO_ANSWER)
        return self._to_result(response)

    @staticmethod
    def _to_result(response: httpx.Response) -> BillerResult:
        if response.status_code >= 500:
            return BillerResult(Outcome.NO_ANSWER)
        try:
            root = ET.fromstring(response.text)
        except ET.ParseError:
            return BillerResult(Outcome.NO_ANSWER)  # unreadable answer: we do not know
        if root.findtext("Status") == "OK":
            return BillerResult(Outcome.CONFIRMED, biller_reference=root.findtext("Id"))
        code = root.findtext("ErrorCode")
        return BillerResult(Outcome.REFUSED, reason_code=ERROR_CODES.get(code, "UNKNOWN_BILLER_ERROR"))
