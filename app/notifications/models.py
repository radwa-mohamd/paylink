
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    DateTime, Integer, Numeric, String, Text,
    UniqueConstraint, func
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint(
            "event_id",
            "channel",
            name="uq_notification_event_channel"
        ),
    )

    notification_id: Mapped[int] = mapped_column(
        Integer, primary_key=True
    )
    event_id: Mapped[str] = mapped_column(
        String(100), nullable=False, index=True
    )
    payment_id: Mapped[int] = mapped_column(
        Integer, nullable=False, index=True
    )
    customer_id: Mapped[int] = mapped_column(
        Integer, nullable=False, index=True
    )
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    amount: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    biller: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    fee: Mapped[Decimal | None] = mapped_column(
        Numeric(12, 2), nullable=True
    )
    reference: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="PENDING"
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    last_error: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
