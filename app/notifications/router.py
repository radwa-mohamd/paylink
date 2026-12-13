
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.notifications.models import Notification

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("/{notification_id}")
def get_notification(
    notification_id: int,
    db: Session = Depends(get_db)
):
    item = db.get(Notification, notification_id)

    if item is None:
        raise HTTPException(
            status_code=404,
            detail="Notification not found"
        )

    return _serialize(item)


@router.get("/payment/{payment_id}")
def list_payment_notifications(
    payment_id: int,
    db: Session = Depends(get_db)
):
    items = db.scalars(
        select(Notification)
        .where(Notification.payment_id == payment_id)
        .order_by(Notification.notification_id)
    ).all()

    return [_serialize(item) for item in items]


def _serialize(item: Notification) -> dict:
    return {
        "notification_id": item.notification_id,
        "event_id": item.event_id,
        "payment_id": item.payment_id,
        "customer_id": item.customer_id,
        "channel": item.channel,
        "message": item.message,
        "status": item.status,
        "attempts": item.attempts,
        "last_error": item.last_error,
        "created_at": (
            item.created_at.isoformat() if item.created_at else None
        ),
        "sent_at": item.sent_at.isoformat() if item.sent_at else None,
    }
