from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.payments import repository
from app.payments.router import get_payment_service
from app.payments.service import CustomerNotFoundError, PaymentService

support_router = APIRouter(prefix="/support", tags=["support"])
admin_router = APIRouter(prefix="/admin", tags=["admin"])


class BlockRequest(BaseModel):
    reason: str = Field(min_length=1)
    actor_id: int | None = None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@support_router.get("/payments/{reference}")
def search_payment(reference: str, db: Session = Depends(get_db)):
    """FR-20: find a payment by reference and show its full history."""
    payment = repository.get_payment_by_reference(db, reference)
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")
    history = repository.get_payment_history(db, payment.payment_id)
    return {
        "payment_id": payment.payment_id,
        "reference": payment.reference,
        "customer_id": payment.customer_id,
        "biller_id": payment.biller_id,
        "account_ref": payment.account_ref,
        "bill_amount": str(payment.bill_amount),
        "fee_amount": str(payment.fee_amount),
        "total_amount": str(payment.total_amount),
        "state": payment.state,
        "reason": payment.reason,
        "biller_reference": payment.biller_reference,
        "created_at": _iso(payment.created_at),
        "history": [
            {
                "from_state": h.from_state,
                "to_state": h.to_state,
                "reason": h.reason,
                "created_at": _iso(h.created_at),
            }
            for h in history
        ],
    }


@support_router.post("/accounts/{customer_id}/block")
def block_account(
    customer_id: int,
    body: BlockRequest,
    db: Session = Depends(get_db),
    service: PaymentService = Depends(get_payment_service),
):
    """FR-21: block an account. The change is written to the audit log (FR-25)."""
    return _change_status(db, service.block_customer, customer_id, "BLOCKED", body)


@support_router.post("/accounts/{customer_id}/unblock")
def unblock_account(
    customer_id: int,
    body: BlockRequest,
    db: Session = Depends(get_db),
    service: PaymentService = Depends(get_payment_service),
):
    """FR-21: unblock an account (also clears a temporary velocity block)."""
    return _change_status(db, service.unblock_customer, customer_id, "ACTIVE", body)


def _change_status(db: Session, action, customer_id: int, new_status: str, body: BlockRequest):
    try:
        action(
            db,
            customer_id=customer_id,
            actor_id=body.actor_id,
            actor_role="SUPPORT",
            reason=body.reason,
        )
        db.commit()
    except CustomerNotFoundError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"customer_id": customer_id, "status": new_status}


@admin_router.get("/audit-logs")
def list_audit_logs(
    target_type: str | None = None,
    target_id: int | None = None,
    actor_id: int | None = None,
    db: Session = Depends(get_db),
):
    """FR-25: read the audit log (admin only, append only)."""
    rows = repository.list_audit_logs(
        db, target_type=target_type, target_id=target_id, actor_id=actor_id
    )
    return [
        {
            "audit_id": r.audit_id,
            "actor_id": r.actor_id,
            "actor_role": r.actor_role,
            "action": r.action,
            "target_type": r.target_type,
            "target_id": r.target_id,
            "old_value": r.old_value,
            "new_value": r.new_value,
            "reason": r.reason,
            "created_at": _iso(r.created_at),
        }
        for r in rows
    ]