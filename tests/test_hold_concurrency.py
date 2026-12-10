import threading
from decimal import Decimal

from sqlalchemy import text

from app.database import SessionLocal
from app.wallet.ledger import InsufficientFunds
from app.wallet.repository import add_entry, create_wallet, get_balances, hold_funds

PHONE = "01000000099"


def _cleanup():
    session = SessionLocal()
    session.execute(
        text(
            "DELETE FROM ledger_entries WHERE wallet_id IN ("
            "SELECT w.wallet_id FROM wallets w "
            "JOIN customers c ON c.customer_id = w.customer_id WHERE c.phone = :phone)"
        ),
        {"phone": PHONE},
    )
    session.execute(
        text(
            "DELETE FROM wallets WHERE customer_id IN ("
            "SELECT customer_id FROM customers WHERE phone = :phone)"
        ),
        {"phone": PHONE},
    )
    session.execute(text("DELETE FROM customers WHERE phone = :phone"), {"phone": PHONE})
    session.commit()
    session.close()


def test_two_simultaneous_holds_only_one_succeeds():
    _cleanup()
    setup = SessionLocal()
    try:
        wallet_id = create_wallet(setup, name="Race", phone=PHONE)
        add_entry(setup, wallet_id, "TOP_UP", Decimal("100.00"))
        setup.commit()

        results = []

        def try_hold():
            session = SessionLocal()
            try:
                hold_funds(session, wallet_id, Decimal("70.00"))
                session.commit()
                results.append("ok")
            except InsufficientFunds:
                session.rollback()
                results.append("rejected")
            finally:
                session.close()

        threads = [threading.Thread(target=try_hold) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        available, held = get_balances(setup, wallet_id)

        assert sorted(results) == ["ok", "rejected"]
        assert available == Decimal("30.00")
        assert held == Decimal("70.00")
    finally:
        setup.close()
        _cleanup()