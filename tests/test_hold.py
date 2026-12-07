from decimal import Decimal

import pytest

from app.wallet.ledger import InsufficientFunds, hold


def test_hold_is_rejected_when_available_balance_is_not_enough():
    entries = [("TOP_UP", Decimal("100.00"))]

    with pytest.raises(InsufficientFunds):
        hold(entries, Decimal("150.00"))