import hashlib
import os
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.wallet.limits import DAILY_LIMITS
from app.wallet.repository import add_entry, get_balances

router = APIRouter(tags=["accounts and wallet"])


class RegisterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    phone: str = Field(min_length=5, max_length=20)
    password: str = Field(min_length=6)


class TopUpRequest(BaseModel):
    method: Literal["CARD", "AGENT_CASH"]
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    agent_id: int | None = None


def _hash_password(password):
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100_000)
    return salt.hex() + ":" + digest.hex()


def _ensure_wallet(db, wallet_id):
    found = db.execute(
        text("SELECT 1 FROM wallets WHERE wallet_id = :w"), {"w": wallet_id}
    ).first()
    if found is None:
        raise HTTPException(status_code=404, detail="Wallet not found")


@router.post("/customers", status_code=201)
def register_customer(body: RegisterRequest, db: Session = Depends(get_db)):
    """Register a customer with level BASIC. A wallet is created automatically."""
    try:
        customer_id = db.execute(
            text(
                "INSERT INTO customers (name, phone, password_hash) "
                "VALUES (:name, :phone, :password_hash) RETURNING customer_id"
            ),
            {
                "name": body.name,
                "phone": body.phone,
                "password_hash": _hash_password(body.password),
            },
        ).scalar_one()
        wallet_id = db.execute(
            text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
            {"c": customer_id},
        ).scalar_one()
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Phone number is already registered")
    return {
        "customer_id": customer_id,
        "wallet_id": wallet_id,
        "verification_level": "BASIC",
    }


@router.post("/customers/{customer_id}/upgrade")
def upgrade_customer(customer_id: int, db: Session = Depends(get_db)):
    """Upgrade a customer to VERIFIED, which raises the daily limit."""
    row = db.execute(
        text(
            "UPDATE customers SET verification_level = 'VERIFIED' "
            "WHERE customer_id = :c RETURNING customer_id"
        ),
        {"c": customer_id},
    ).first()
    if row is None:
        db.rollback()
        raise HTTPException(status_code=404, detail="Customer not found")
    db.commit()
    return {
        "customer_id": customer_id,
        "verification_level": "VERIFIED",
        "daily_limit": str(DAILY_LIMITS["VERIFIED"]),
    }


@router.get("/wallets/{wallet_id}/balance")
def wallet_balance(wallet_id: int, db: Session = Depends(get_db)):
    """Available and held balance, computed from the ledger."""
    _ensure_wallet(db, wallet_id)
    available, held = get_balances(db, wallet_id)
    return {"wallet_id": wallet_id, "available": str(available), "held": str(held)}


@router.get("/wallets/{wallet_id}/transactions")
def wallet_transactions(wallet_id: int, db: Session = Depends(get_db)):
    """Transaction history of a wallet: its ledger entries, newest first."""
    _ensure_wallet(db, wallet_id)
    rows = db.execute(
        text(
            "SELECT entry_id, entry_type, amount, created_at FROM ledger_entries "
            "WHERE wallet_id = :w ORDER BY entry_id DESC"
        ),
        {"w": wallet_id},
    ).all()
    return [
        {
            "entry_id": row.entry_id,
            "entry_type": row.entry_type,
            "amount": str(row.amount),
            "created_at": row.created_at.isoformat(),
        }
        for row in rows
    ]


@router.post("/wallets/{wallet_id}/top-ups", status_code=201)
def top_up_wallet(wallet_id: int, body: TopUpRequest, db: Session = Depends(get_db)):
    """Top up a wallet by simulated card or agent cash."""
    _ensure_wallet(db, wallet_id)
    if body.method == "AGENT_CASH" and body.agent_id is None:
        raise HTTPException(status_code=422, detail="agent_id is required for AGENT_CASH")
    try:
        top_up_id = db.execute(
            text(
                "INSERT INTO top_ups (wallet_id, agent_id, method, amount, status) "
                "VALUES (:w, :agent, :method, :amount, 'SUCCESS') RETURNING top_up_id"
            ),
            {
                "w": wallet_id,
                "agent": body.agent_id,
                "method": body.method,
                "amount": body.amount,
            },
        ).scalar_one()
        add_entry(db, wallet_id, "TOP_UP", body.amount)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=404, detail="Agent not found")
    available, held = get_balances(db, wallet_id)
    return {"top_up_id": top_up_id, "available": str(available), "held": str(held)}