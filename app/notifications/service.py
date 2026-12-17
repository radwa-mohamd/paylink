import os
import time
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.notifications.models import Notification
from app.notifications.providers import (
    MockPushProvider,
    MockSMSProvider,
    NotificationProvider,
)
from app.notifications.templates import (
    payment_completed,
    payment_failed,
    payment_processing,
    payment_refunded,
)

SUPPORTED_EVENT_TYPES = {
    "payment.completed",
    "payment.failed",
    "payment.unknown",
    "payment.refunded",
}

MAX_RETRIES = int(os.getenv("NOTIFICATION_MAX_RETRIES", "3"))
RETRY_DELAY_SECONDS = float(
    os.getenv("NOTIFICATION_RETRY_DELAY_SECONDS", "1")
)


class NotificationService:
    def __init__(
        self,
        sms: NotificationProvider | None = None,
        push: NotificationProvider | None = None,
        *,
        max_retries: int = MAX_RETRIES,
        retry_delay_seconds: float = RETRY_DELAY_SECONDS,
        sleeper=time.sleep,
    ):
        if max_retries < 0 or retry_delay_seconds < 0:
            raise ValueError("Retry configuration cannot be negative")

        self.max_retries = max_retries
        self.retry_delay_seconds = retry_delay_seconds
        self.sleeper = sleeper

        self.providers = {
            "SMS": sms or MockSMSProvider(),
            "PUSH": push or MockPushProvider(),
        }

    def create_for_payment_event(
        self, db: Session, event: dict
    ) -> list[Notification]:

        event_type = event.get("event_type")

        if event_type not in SUPPORTED_EVENT_TYPES:
            raise ValueError(f"Unsupported event type: {event_type}")

        event_id = str(event["event_id"])
        payment_id = int(event["payment_id"])
        customer_id = int(event["customer_id"])

        amount = Decimal(str(event.get("amount", "0")))
        fee = Decimal(str(event.get("fee", "0")))
        biller = str(event.get("biller", "your biller"))
        reference = str(event.get("reference", payment_id))

        if event_type == "payment.completed":
            message = payment_completed(
                amount=amount,
                biller=biller,
                fee=fee,
                reference=reference,
            )
            channels = ("SMS", "PUSH")
        elif event_type == "payment.refunded":
            message = payment_refunded(
                amount=amount, biller=biller, reference=reference
            )
            channels = ("SMS",)
        elif event_type == "payment.unknown":
            message = payment_processing(biller=biller, reference=reference)
            channels = ("SMS",)
        else:
            message = payment_failed(
                biller=biller,
                reason=str(
                    event.get("reason", "Payment was declined")
                ),
            )
            channels = ("SMS",)

        created = []

        for channel in channels:
            existing = db.scalar(
                select(Notification).where(
                    Notification.event_id == event_id,
                    Notification.channel == channel,
                )
            )

            if existing:
                created.append(existing)
                continue

            notification = Notification(
                event_id=event_id,
                payment_id=payment_id,
                customer_id=customer_id,
                channel=channel,
                message=message,
                amount=amount,
                biller=biller,
                fee=fee,
                reference=reference,
                status="PENDING",
                attempts=0,
            )

            db.add(notification)
            created.append(notification)

        db.commit()

        for item in created:
            db.refresh(item)

        return created

    def deliver(
        self,
        db: Session,
        notification: Notification,
        recipient: str,
    ) -> Notification:

        if notification.status in {"SENT", "UNDELIVERED"}:
            return notification

        if not recipient:
            notification.last_error = "Recipient is missing"
            notification.status = "UNDELIVERED"
            db.commit()
            db.refresh(notification)
            return notification

        provider = self.providers[notification.channel]

        remaining_attempts = (
            self.max_retries + 1 - notification.attempts
        )

        for attempt_index in range(max(0, remaining_attempts)):
            notification.attempts += 1

            try:
                success = provider.send(
                    recipient,
                    notification.message,
                )

                if success is False:
                    raise RuntimeError("Notification provider failed")

                notification.status = "SENT"
                notification.sent_at = datetime.now(timezone.utc)
                notification.last_error = None
                break

            except Exception as exc:
                notification.last_error = str(exc)[:1000]
                notification.status = "PENDING"

                if (
                    attempt_index < remaining_attempts - 1
                    and self.retry_delay_seconds
                ):
                    self.sleeper(self.retry_delay_seconds)

        if (
            notification.status != "SENT"
            and notification.attempts >= self.max_retries + 1
        ):
            notification.status = "UNDELIVERED"

        db.commit()
        db.refresh(notification)

        return notification

    def process_event(
        self,
        db: Session,
        event: dict,
        recipients: dict[str, str],
    ) -> list[Notification]:

        notifications = self.create_for_payment_event(db, event)

        for notification in notifications:
            recipient = recipients.get(notification.channel, "")
            self.deliver(db, notification, recipient)

        return notifications