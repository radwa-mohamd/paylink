from decimal import Decimal

import pytest

from app.wallet.ledger import InsufficientFunds, compute_balances, hold


def test_hold_is_rejected_when_available_balance_is_not_enough():
    entries = [("TOP_UP", Decimal("100.00"))]

    with pytest.raises(InsufficientFunds):
        hold(entries, Decimal("150.00"))

        

def test_hold_succeeds_when_available_balance_is_enough():
    entries = [("TOP_UP", Decimal("500.00"))]

    new_entry = hold(entries, Decimal("352.50"))

    assert new_entry == ("HOLD", Decimal("352.50"))
    available, held = compute_balances(entries + [new_entry])
    assert available == Decimal("147.50")
    assert held == Decimal("352.50")