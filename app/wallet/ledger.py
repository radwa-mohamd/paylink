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