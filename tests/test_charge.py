from decimal import Decimal

import pytest

from app.wallet.ledger import InsufficientHeld, charge, compute_balances, hold, refund


def test_charge_turns_held_money_into_a_final_charge():
    entries = [("TOP_UP", Decimal("500.00"))]
    entries.append(hold(entries, Decimal("352.50")))
    entries.append(charge(entries, Decimal("352.50")))

    available, held = compute_balances(entries)

    assert available == Decimal("147.50")
    assert held == Decimal("0.00")


def test_charge_is_rejected_when_amount_is_more_than_held():
    entries = [("TOP_UP", Decimal("500.00"))]
    entries.append(hold(entries, Decimal("100.00")))

    with pytest.raises(InsufficientHeld):
        charge(entries, Decimal("150.00"))


def test_refund_returns_money_to_available():
    entries = [("TOP_UP", Decimal("500.00"))]
    entries.append(hold(entries, Decimal("352.50")))
    entries.append(charge(entries, Decimal("352.50")))
    entries.append(refund(entries, Decimal("352.50")))

    available, held = compute_balances(entries)

    assert available == Decimal("500.00")
    assert held == Decimal("0.00")