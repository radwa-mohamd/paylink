from decimal import Decimal

# For each entry type: (effect on available, effect on held).
# +1 adds the amount, -1 subtracts it, 0 leaves the balance unchanged.
EFFECTS = {
    "TOP_UP": (1, 0),
    "REFUND": (1, 0),
    "COMMISSION": (1, 0),
    "HOLD": (-1, 1),
    "RELEASE": (1, -1),
    "CHARGE": (0, -1),
}


class InsufficientFunds(Exception):
    """Raised when the available balance cannot cover a hold."""


class InsufficientHeld(Exception):
    """Raised when a release is bigger than the held balance."""


def compute_balances(entries):
    """Return (available, held) computed from ledger entries.

    Each entry is a pair (entry_type, amount). Amounts are always positive,
    and EFFECTS says how each entry type changes the two balances.
    """
    available = Decimal("0")
    held = Decimal("0")

    for entry_type, amount in entries:
        available_sign, held_sign = EFFECTS[entry_type]
        available += available_sign * amount
        held += held_sign * amount

    return available, held


def hold(entries, amount):
    """Reserve money for a payment.

    Returns the new HOLD ledger entry, or raises InsufficientFunds
    if the available balance is less than the amount.
    """
    available, _ = compute_balances(entries)

    if available < amount:
        raise InsufficientFunds(f"available {available} is less than {amount}")

    return ("HOLD", amount)


def release(entries, amount):
    """Return held money to the available balance (for example, a failed payment).

    Raises InsufficientHeld if the amount is more than the held balance.
    """
    _, held = compute_balances(entries)

    if held < amount:
        raise InsufficientHeld(f"held {held} is less than {amount}")

    return ("RELEASE", amount)



def charge(entries, amount):
    """Turn held money into a final charge (the biller confirmed the payment).

    Raises InsufficientHeld if the amount is more than the held balance.
    """
    _, held = compute_balances(entries)

    if held < amount:
        raise InsufficientHeld(f"held {held} is less than {amount}")

    return ("CHARGE", amount)


def refund(entries, amount):
    """Return money to the available balance after a completed payment."""
    return ("REFUND", amount)