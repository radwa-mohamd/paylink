from sqlalchemy import text

from app.wallet.ledger import compute_balances


def create_wallet(db, name, phone):
    """Create a customer with a wallet and return the wallet id.

    The password hash is a placeholder for now. Real registration comes later.
    """
    customer_id = db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash) "
            "VALUES (:name, :phone, 'placeholder') RETURNING customer_id"
        ),
        {"name": name, "phone": phone},
    ).scalar_one()

    return db.execute(
        text("INSERT INTO wallets (customer_id) VALUES (:customer_id) RETURNING wallet_id"),
        {"customer_id": customer_id},
    ).scalar_one()


def add_entry(db, wallet_id, entry_type, amount):
    """Store one ledger entry. The caller decides when to commit."""
    db.execute(
        text(
            "INSERT INTO ledger_entries (wallet_id, entry_type, amount) "
            "VALUES (:wallet_id, :entry_type, :amount)"
        ),
        {"wallet_id": wallet_id, "entry_type": entry_type, "amount": amount},
    )


def get_balances(db, wallet_id):
    """Read the wallet's ledger entries and compute (available, held)."""
    rows = db.execute(
        text(
            "SELECT entry_type, amount FROM ledger_entries "
            "WHERE wallet_id = :wallet_id ORDER BY entry_id"
        ),
        {"wallet_id": wallet_id},
    ).all()

    return compute_balances([(row.entry_type, row.amount) for row in rows])