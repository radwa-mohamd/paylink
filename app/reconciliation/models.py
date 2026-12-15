from dataclasses import dataclass
from decimal import Decimal

from app.billers.base import BillerResult


@dataclass(frozen=True)
class SettlementRow:
    reference: str
    amount: Decimal
    status: str


@dataclass(frozen=True)
class PaymentRecord:
    """A payment as Payment Processing knows it.

    `amount` is the amount sent to the biller, without PayLink's service fee.
    `state` is one of the payment life cycle states (Completed, Unknown, ...).
    """

    payment_id: int
    reference: str
    amount: Decimal
    state: str


@dataclass(frozen=True)
class Difference:
    type: str  # STATUS, AMOUNT, UNKNOWN_TO_PAYLINK, MISSING_IN_FILE
    reference: str
    payment_id: int | None


@dataclass(frozen=True)
class Resolution:
    reference: str
    result: BillerResult


@dataclass
class ReconcileResult:
    differences: list[Difference]
    resolutions: list[Resolution]
