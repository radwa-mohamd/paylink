from decimal import Decimal

import httpx

from app.billers.base import BillerAdapter, BillerResult, BillInquiry, Outcome


class ElectroCoAdapter(BillerAdapter):
    """ElectroCo: REST/JSON, fast, confirms immediately (API v1)."""

    def __init__(self, base_url: str, timeout_seconds: float = 10, transport=None):
        self.timeout_seconds = timeout_seconds
        self._client = httpx.Client(
            base_url=base_url,
            timeout=timeout_seconds,
            transport=transport,
        )

    def inquire(self, account_ref: str) -> BillInquiry:
        response = self._client.get("/bills", params={"meter_number": account_ref})
        response.raise_for_status()
        return BillInquiry(amount_due=Decimal(str(response.json()["amount_due"])))

    def pay(self, reference: str, amount: Decimal) -> BillerResult:
        try:
            response = self._client.post(
                "/payments",
                json={"reference": reference, "amount": str(amount)},
            )
        except httpx.TransportError:  # timeout, connection refused, ...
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
        if response.status_code >= 500:  # the biller broke: we do not know what happened
            return BillerResult(Outcome.NO_ANSWER)
        body = response.json()
        if response.status_code == 200 and body.get("status") == "paid":
            return BillerResult(Outcome.CONFIRMED, biller_reference=body.get("id"))
        return BillerResult(Outcome.REFUSED, reason_code=body.get("error", "UNKNOWN"))
