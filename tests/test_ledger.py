from decimal import Decimal

from app.wallet.ledger import compute_balances


def test_top_up_then_hold_splits_available_and_held():
    entries = [
        ("TOP_UP", Decimal("1000.00")),
        ("HOLD", Decimal("352.50")),
    ]

    available, held = compute_balances(entries)

    assert available == Decimal("647.50")
    assert held == Decimal("352.50")

    def release(entries, amount):
        """Return held money to the available balance (for example, a failed payment)."""
        return ("RELEASE", amount)