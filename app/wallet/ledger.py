from decimal import Decimal


def compute_balances(entries):
    """Return (available, held) computed from ledger entries.

    Each entry is a pair (entry_type, amount). Amounts are always positive,
    and the entry type decides the effect:
    TOP_UP, REFUND, COMMISSION: available +
    HOLD: available -, held +
    RELEASE: available +, held -
    CHARGE: held -
    """
    available = Decimal("0")
    held = Decimal("0")

    for entry_type, amount in entries:
        if entry_type in ("TOP_UP", "REFUND", "COMMISSION"):
            available += amount
        elif entry_type == "HOLD":
            available -= amount
            held += amount
        elif entry_type == "RELEASE":
            available += amount
            held -= amount
        elif entry_type == "CHARGE":
            held -= amount

    return available, held