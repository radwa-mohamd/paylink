from enum import Enum


class PaymentState(str, Enum):
    """Exact payment lifecycle states from docs/design/payment-state.mmd."""

    INITIATED = "Initiated"
    FUNDS_HELD = "FundsHeld"
    SENT_TO_BILLER = "SentToBiller"
    COMPLETED = "Completed"
    FAILED = "Failed"
    UNKNOWN = "Unknown"
    REJECTED = "Rejected"
    REFUNDED = "Refunded"
