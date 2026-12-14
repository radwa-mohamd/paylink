from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum


class InquiryNotSupported(Exception):
    """The biller has no live bill inquiry (TopUpNet, NetCo)."""


class Outcome(str, Enum):
    CONFIRMED = "CONFIRMED"  # biller says paid
    REFUSED = "REFUSED"  # biller says no
    NO_ANSWER = "NO_ANSWER"  # timeout: Payment Processing makes it Unknown
    ACCEPTED = "ACCEPTED"  # asynchronous biller: result comes later by callback


@dataclass(frozen=True)
class BillerResult:
    outcome: Outcome
    reason_code: str | None = None
    biller_reference: str | None = None


@dataclass(frozen=True)
class BillInquiry:
    amount_due: Decimal
    currency: str = "EGP"


class BillerAdapter(ABC):
    """One adapter per biller. It hides the biller's protocol and format.

    Adapters only report what the biller said. The payment state machine
    belongs to Payment Processing.
    """

    @abstractmethod
    def inquire(self, account_ref: str) -> BillInquiry: ...

    @abstractmethod
    def pay(self, reference: str, amount: Decimal) -> BillerResult: ...

    @abstractmethod
    def query_status(self, reference: str) -> BillerResult: ...
