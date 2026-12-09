from decimal import Decimal

import pytest

from app.wallet.ledger import InsufficientHeld, compute_balances, hold, release


def test_release_returns_held_money_to_available():
    entries = [("TOP_UP", Decimal("500.00"))]
    entries.append(hold(entries, Decimal("352.50")))
    entries.append(release(entries, Decimal("352.50")))

    available, held = compute_balances(entries)

    assert available == Decimal("500.00")
    assert held == Decimal("0.00")


def test_release_is_rejected_when_amount_is_more_than_held():
    entries = [("TOP_UP", Decimal("500.00"))]
    entries.append(hold(entries, Decimal("100.00")))

    with pytest.raises(InsufficientHeld):
        release(entries, Decimal("150.00"))