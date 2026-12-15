from decimal import Decimal

import httpx

from app.billers.base import BillerAdapter, BillerResult, BillInquiry, InquiryNotSupported, Outcome


class TopUpNetAdapter(BillerAdapter):
    """TopUpNet: REST/JSON, asynchronous. It says "accepted" now and calls us back later."""

    def __init__(
        self, base_url: str, callback_url: str, timeout_seconds: float = 10, transport=None
    ):
        self.timeout_seconds = timeout_seconds
        self.callback_url = callback_url
        self._client = httpx.Client(
            base_url=base_url,
            timeout=timeout_seconds,
            transport=transport,
        )

    def inquire(self, account_ref: str) -> BillInquiry:
        raise InquiryNotSupported("TopUpNet has no bill inquiry")

    def pay(self, reference: str, amount: Decimal) -> BillerResult:
        try:
            response = self._client.post(
                "/topups",
                json={
                    "reference": reference,
                    "amount": str(amount),
                    "callback_url": self.callback_url,
                },
            )
        except httpx.TransportError:
            return BillerResult(Outcome.NO_ANSWER)
        if response.status_code >= 500:
            return BillerResult(Outcome.NO_ANSWER)
        if response.status_code == 202:
            return BillerResult(Outcome.ACCEPTED)
        return BillerResult(Outcome.REFUSED, reason_code=response.json().get("error", "UNKNOWN"))

    def query_status(self, reference: str) -> BillerResult:
        try:
            response = self._client.get(f"/topups/{reference}")
        except httpx.TransportError:
            return BillerResult(Outcome.NO_ANSWER)
        if response.status_code >= 500:
            return BillerResult(Outcome.NO_ANSWER)
        status = response.json().get("status")
        if status == "success":
            return BillerResult(Outcome.CONFIRMED)
        if status == "failed":
            return BillerResult(Outcome.REFUSED, reason_code="TOPUPNET_FAILED")
        return BillerResult(Outcome.ACCEPTED)  # still pending
