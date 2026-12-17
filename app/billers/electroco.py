"""ElectroCo adapter. Version 1 and version 2 of ElectroCo's API live in this file only.

v1: JSON, amounts in pounds as strings, no signature.
v2: new field names, amounts in piasters (integers), every request signed (HMAC-SHA256).

The version is chosen by configuration (ELECTROCO_API_VERSION). The adapter's public
interface is the same for both, so no other module knows which version is running.
"""
import hashlib
import hmac
import json
import os
import time
from decimal import Decimal
from urllib.parse import urlencode

import httpx

from app.billers.base import BillerAdapter, BillerResult, BillInquiry, Outcome


def sign_v2(secret: str, timestamp: str, method: str, target: str, body: str) -> str:
    """Signature of a v2 request: HMAC-SHA256 over timestamp, method, path+query and body."""
    message = "\n".join([timestamp, method, target, body])
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def to_piasters(amount: Decimal) -> int:
    """Pounds to piasters. A fraction of a piaster is an error: money is never rounded here."""
    piasters = amount * 100
    if piasters != piasters.to_integral_value():
        raise ValueError(f"{amount} EGP is not a whole number of piasters")
    return int(piasters)


def from_piasters(piasters: int) -> Decimal:
    return (Decimal(piasters) / 100).quantize(Decimal("0.01"))


class _CodecV1:
    """ElectroCo API v1."""

    def inquiry_target(self, account_ref: str) -> str:
        return "/bills?" + urlencode({"meter_number": account_ref})

    pay_target = "/payments"

    def status_target(self, reference: str) -> str:
        return f"/payments/{reference}"

    def pay_body(self, reference: str, amount: Decimal) -> dict:
        return {"reference": reference, "amount": str(amount)}

    def headers(self, method: str, target: str, body: str) -> dict:
        return {}

    def amount_due(self, data: dict) -> Decimal:
        return Decimal(str(data["amount_due"]))

    def result(self, status_code: int, data: dict) -> BillerResult:
        if status_code == 200 and data.get("status") == "paid":
            return BillerResult(Outcome.CONFIRMED, biller_reference=data.get("id"))
        return BillerResult(Outcome.REFUSED, reason_code=data.get("error", "UNKNOWN"))


class _CodecV2:
    """ElectroCo API v2: renamed fields, piasters, signed requests."""

    def __init__(self, secret: str | None):
        if not secret:
            raise ValueError("ElectroCo API v2 needs a signing secret (ELECTROCO_SECRET)")
        self._secret = secret

    def inquiry_target(self, account_ref: str) -> str:
        return "/v2/bills?" + urlencode({"meter": account_ref})

    pay_target = "/v2/payments"

    def status_target(self, reference: str) -> str:
        return f"/v2/payments/{reference}"

    def pay_body(self, reference: str, amount: Decimal) -> dict:
        return {"transaction_ref": reference, "amount_piasters": to_piasters(amount)}

    def headers(self, method: str, target: str, body: str) -> dict:
        timestamp = str(int(time.time()))
        return {
            "x-timestamp": timestamp,
            "x-signature": sign_v2(self._secret, timestamp, method, target, body),
        }

    def amount_due(self, data: dict) -> Decimal:
        return from_piasters(data["amount_due_piasters"])

    def result(self, status_code: int, data: dict) -> BillerResult:
        if status_code == 401:  # our signature was not accepted: nothing was paid
            return BillerResult(Outcome.REFUSED, reason_code="ELECTROCO_AUTH_FAILED")
        if status_code == 200 and data.get("result") == "SUCCESS":
            return BillerResult(Outcome.CONFIRMED, biller_reference=data.get("transaction_id"))
        return BillerResult(Outcome.REFUSED, reason_code=data.get("error_code", "UNKNOWN"))


CODECS = {1: lambda secret: _CodecV1(), 2: _CodecV2}


class ElectroCoAdapter(BillerAdapter):
    """ElectroCo: REST/JSON, fast, confirms immediately."""

    def __init__(
        self,
        base_url: str,
        timeout_seconds: float = 10,
        transport=None,
        api_version: int | None = None,
        secret: str | None = None,
    ):
        version = int(api_version or os.environ.get("ELECTROCO_API_VERSION", "1"))
        if version not in CODECS:
            raise ValueError(f"unsupported ElectroCo API version: {version}")
        self.api_version = version
        self.timeout_seconds = timeout_seconds
        self._codec = CODECS[version](secret or os.environ.get("ELECTROCO_SECRET"))
        self._client = httpx.Client(
            base_url=base_url,
            timeout=timeout_seconds,
            transport=transport,
        )

    def inquire(self, account_ref: str) -> BillInquiry:
        response = self._send("GET", self._codec.inquiry_target(account_ref))
        response.raise_for_status()
        return BillInquiry(amount_due=self._codec.amount_due(response.json()))

    def pay(self, reference: str, amount: Decimal) -> BillerResult:
        body = json.dumps(self._codec.pay_body(reference, amount))
        return self._outcome("POST", self._codec.pay_target, body)

    def query_status(self, reference: str) -> BillerResult:
        return self._outcome("GET", self._codec.status_target(reference))

    def _send(self, method: str, target: str, body: str = "") -> httpx.Response:
        headers = self._codec.headers(method, target, body)
        if body:
            headers["content-type"] = "application/json"
        return self._client.request(method, target, content=body or None, headers=headers)

    def _outcome(self, method: str, target: str, body: str = "") -> BillerResult:
        try:
            response = self._send(method, target, body)
        except httpx.TransportError:  # timeout, connection refused, ...
            return BillerResult(Outcome.NO_ANSWER)
        if response.status_code >= 500:  # the biller broke: we do not know what happened
            return BillerResult(Outcome.NO_ANSWER)
        try:
            data = response.json()
        except ValueError:  # unreadable answer: we do not know what happened
            return BillerResult(Outcome.NO_ANSWER)
        return self._codec.result(response.status_code, data)
