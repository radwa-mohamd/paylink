from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.wallet.ledger import InsufficientHeld
from app.wallet.repository import (
    add_entry,
    charge_funds,
    create_wallet,
    credit_commission,
    get_balances,
    hold_funds,
    release_funds,
)

PAYMENT = "PAYMENT"


def _wallet_with_hold(db):
    wallet_id = create_wallet(db, name="Pay", phone="01000000002")
    add_entry(db, wallet_id, "TOP_UP", Decimal("500.00"))
    assert hold_funds(db, wallet_id, Decimal("100.00"), PAYMENT, 1) is True
    return wallet_id


def test_hold_with_the_same_reference_is_applied_once(db):
    wallet_id = _wallet_with_hold(db)
    assert hold_funds(db, wallet_id, Decimal("100.00"), PAYMENT, 1) is False

    available, held = get_balances(db, wallet_id)
    assert available == Decimal("400.00")
    assert held == Decimal("100.00")


def test_release_is_applied_once_even_if_repeated(db):
    wallet_id = _wallet_with_hold(db)
    assert release_funds(db, wallet_id, Decimal("100.00"), PAYMENT, 1) is True
    assert release_funds(db, wallet_id, Decimal("100.00"), PAYMENT, 1) is False

    available, held = get_balances(db, wallet_id)
    assert available == Decimal("500.00")
    assert held == Decimal("0.00")


def test_charge_is_applied_once_even_if_repeated(db):
    wallet_id = _wallet_with_hold(db)
    assert charge_funds(db, wallet_id, Decimal("100.00"), PAYMENT, 1) is True
    assert charge_funds(db, wallet_id, Decimal("100.00"), PAYMENT, 1) is False

    available, held = get_balances(db, wallet_id)
    assert available == Decimal("400.00")
    assert held == Decimal("0.00")


def test_release_after_charge_is_rejected(db):
    wallet_id = _wallet_with_hold(db)
    charge_funds(db, wallet_id, Decimal("100.00"), PAYMENT, 1)

    with pytest.raises(InsufficientHeld):
        release_funds(db, wallet_id, Decimal("100.00"), PAYMENT, 1)


def test_commission_is_credited_once(db):
    agent_wallet = create_wallet(db, name="Agent", phone="01000000003")
    assert credit_commission(db, agent_wallet, Decimal("1.00"), PAYMENT, 1) is True
    assert credit_commission(db, agent_wallet, Decimal("1.00"), PAYMENT, 1) is False

    available, _ = get_balances(db, agent_wallet)
    assert available == Decimal("1.00")


def test_zero_commission_is_skipped(db):
    agent_wallet = create_wallet(db, name="Agent", phone="01000000003")
    assert credit_commission(db, agent_wallet, Decimal("0.00"), PAYMENT, 2) is False

    available, _ = get_balances(db, agent_wallet)
    assert available == Decimal("0.00")


def test_database_refuses_a_duplicate_reference(db):
    wallet_id = _wallet_with_hold(db)
    with pytest.raises(IntegrityError):
        add_entry(db, wallet_id, "HOLD", Decimal("1.00"), PAYMENT, 1)