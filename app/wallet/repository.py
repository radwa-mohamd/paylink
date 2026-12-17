from sqlalchemy import text

from app.wallet.ledger import charge, compute_balances, hold, release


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


def add_entry(db, wallet_id, entry_type, amount, reference_type=None, reference_id=None):
    """Store one ledger entry. The caller decides when to commit.

    reference_type and reference_id say what caused the entry (for example a
    payment). With a reference, the database refuses a second entry of the same
    type for the same wallet and reference.
    """
    db.execute(
        text(
            "INSERT INTO ledger_entries "
            "(wallet_id, entry_type, amount, reference_type, reference_id) "
            "VALUES (:wallet_id, :entry_type, :amount, :reference_type, :reference_id)"
        ),
        {
            "wallet_id": wallet_id,
            "entry_type": entry_type,
            "amount": amount,
            "reference_type": reference_type,
            "reference_id": reference_id,
        },
    )


def _read_entries(db, wallet_id):
    rows = db.execute(
        text(
            "SELECT entry_type, amount FROM ledger_entries "
            "WHERE wallet_id = :wallet_id ORDER BY entry_id"
        ),
        {"wallet_id": wallet_id},
    ).all()
    return [(row.entry_type, row.amount) for row in rows]


def _lock_wallet(db, wallet_id):
    """Lock the wallet row, so two requests for the same wallet run one after the other."""
    row = db.execute(
        text("SELECT wallet_id FROM wallets WHERE wallet_id = :wallet_id FOR UPDATE"),
        {"wallet_id": wallet_id},
    ).first()
    if row is None:
        raise LookupError(f"Wallet {wallet_id} not found")


def _already_recorded(db, wallet_id, entry_type, reference_type, reference_id):
    if reference_type is None or reference_id is None:
        return False
    found = db.execute(
        text(
            "SELECT 1 FROM ledger_entries WHERE wallet_id = :wallet_id "
            "AND entry_type = :entry_type AND reference_type = :reference_type "
            "AND reference_id = :reference_id"
        ),
        {
            "wallet_id": wallet_id,
            "entry_type": entry_type,
            "reference_type": reference_type,
            "reference_id": reference_id,
        },
    ).first()
    return found is not None


def get_balances(db, wallet_id):
    """Read the wallet's ledger entries and compute (available, held)."""
    return compute_balances(_read_entries(db, wallet_id))


def hold_funds(db, wallet_id, amount, reference_type=None, reference_id=None):
    """Hold money for a payment, safely when two requests arrive together.

    The wallet row is locked first (FOR UPDATE), so a second request waits
    until the first one commits and then sees the new balance.
    Returns True when the hold was recorded, and False when the same reference
    was already held (a repeated request). The caller decides when to commit.
    Raises InsufficientFunds if the available balance is not enough.
    """
    _lock_wallet(db, wallet_id)
    if _already_recorded(db, wallet_id, "HOLD", reference_type, reference_id):
        return False
    entry_type, entry_amount = hold(_read_entries(db, wallet_id), amount)
    add_entry(db, wallet_id, entry_type, entry_amount, reference_type, reference_id)
    return True


def release_funds(db, wallet_id, amount, reference_type, reference_id):
    """Return held money to the available balance (a failed payment).

    Returns False if this reference was already released, so a retry or a
    duplicate callback cannot release twice.
    Raises InsufficientHeld if the amount is more than the held balance.
    """
    _lock_wallet(db, wallet_id)
    if _already_recorded(db, wallet_id, "RELEASE", reference_type, reference_id):
        return False
    entry_type, entry_amount = release(_read_entries(db, wallet_id), amount)
    add_entry(db, wallet_id, entry_type, entry_amount, reference_type, reference_id)
    return True


def charge_funds(db, wallet_id, amount, reference_type, reference_id):
    """Turn held money into a final charge (the biller confirmed the payment).

    Returns False if this reference was already charged.
    Raises InsufficientHeld if the amount is more than the held balance.
    """
    _lock_wallet(db, wallet_id)
    if _already_recorded(db, wallet_id, "CHARGE", reference_type, reference_id):
        return False
    entry_type, entry_amount = charge(_read_entries(db, wallet_id), amount)
    add_entry(db, wallet_id, entry_type, entry_amount, reference_type, reference_id)
    return True


def credit_commission(db, wallet_id, amount, reference_type, reference_id):
    """Credit an agent's wallet with the commission of a completed payment.

    Returns False when nothing was recorded: the commission was already
    credited for this reference, or the amount is zero (for example when a
    promotion made the fee 0).
    """
    if amount <= 0:
        return False
    _lock_wallet(db, wallet_id)
    if _already_recorded(db, wallet_id, "COMMISSION", reference_type, reference_id):
        return False
    add_entry(db, wallet_id, "COMMISSION", amount, reference_type, reference_id)
    return True