from decimal import Decimal

from app.wallet.repository import add_entry, create_wallet, get_balances


def test_balances_are_computed_from_stored_ledger_entries(db):
    wallet_id = create_wallet(db, name="Sara", phone="01000000001")
    add_entry(db, wallet_id, "TOP_UP", Decimal("1000.00"))
    add_entry(db, wallet_id, "HOLD", Decimal("352.50"))

    available, held = get_balances(db, wallet_id)

    assert available == Decimal("647.50")
    assert held == Decimal("352.50")