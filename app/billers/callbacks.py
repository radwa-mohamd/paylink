import hashlib
import hmac
import json
from enum import Enum

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.billers.base import BillerResult, Outcome


class CallbackResult(str, Enum):
    PROCESSED = "PROCESSED"
    DUPLICATE = "DUPLICATE"
    INVALID_SIGNATURE = "INVALID_SIGNATURE"
    MALFORMED = "MALFORMED"


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class TopUpNetCallbackHandler:
    """Checks, logs and forwards TopUpNet callbacks. The caller commits.

    Every callback is logged. A database rule allows only one valid first
    callback per reference, so two callbacks at the same moment still
    produce one outcome.
    """

    def __init__(self, db, biller_id: int, secret: str, port):
        self.db = db
        self.biller_id = biller_id
        self.secret = secret
        self.port = port

    def handle(self, body: bytes, signature: str | None) -> CallbackResult:
        if not self._signature_ok(body, signature):
            self._log(None, body, duplicate=False, signature_valid=False)
            return CallbackResult.INVALID_SIGNATURE

        parsed = self._parse(body)
        if parsed is None:
            self._log(None, body, duplicate=False, signature_valid=True)
            return CallbackResult.MALFORMED
        reference, result = parsed

        try:
            with self.db.begin_nested():
                self._log(reference, body, duplicate=False, signature_valid=True)
        except IntegrityError:
            self._log(reference, body, duplicate=True, signature_valid=True)
            return CallbackResult.DUPLICATE

        self.port.report_outcome(reference, result)
        return CallbackResult.PROCESSED

    def _signature_ok(self, body: bytes, signature: str | None) -> bool:
        if not signature:
            return False
        return hmac.compare_digest(sign(self.secret, body), signature)

    @staticmethod
    def _parse(body: bytes):
        try:
            data = json.loads(body)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        reference, status = data.get("reference"), data.get("status")
        if not isinstance(reference, str) or not reference.strip():
            return None
        if status == "success":
            return reference, BillerResult(Outcome.CONFIRMED)
        if status == "failed":
            return reference, BillerResult(Outcome.REFUSED, reason_code="TOPUPNET_FAILED")
        return None

    def _log(self, reference, body: bytes, duplicate: bool, signature_valid: bool) -> None:
        self.db.execute(
            text(
                "INSERT INTO callback_logs "
                "(biller_id, reference, is_duplicate, signature_valid, payload) "
                "VALUES (:biller_id, :reference, :dup, :valid, :payload)"
            ),
            {
                "biller_id": self.biller_id,
                "reference": reference,
                "dup": duplicate,
                "valid": signature_valid,
                "payload": body.decode(errors="replace"),
            },
        )
