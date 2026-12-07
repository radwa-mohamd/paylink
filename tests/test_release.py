from decimal import Decimal

from app.wallet.ledger import compute_balances, hold, release


def test_release_returns_held_money_to_available():
    entries = [("TOP_UP", Decimal("500.00"))]
    entries.append(hold(entries, Decimal("352.50")))
    entries.append(release(entries, Decimal("352.50")))

    available, held = compute_balances(entries)

    assert available == Decimal("500.00")
    assert held == Decimal("0.00")