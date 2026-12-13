"""Observer pattern for payment notifications.

``EventBus`` is the subject: it keeps a list of observers and tells all of them
when a payment event arrives. ``PaymentEventObserver`` is one observer: it turns
the event into SMS / push notifications. A new observer (for example an audit
writer or an e-mail channel) is added with ``subscribe`` and nothing else changes.
"""

from typing import Protocol

from sqlalchemy.orm import Session

from app.notifications.service import NotificationService


class EventObserver(Protocol):
    def update(self, db: Session, event: dict, recipients: dict[str, str]): ...


class EventBus:
    """Subject: holds the observers and notifies them in the order they subscribed."""

    def __init__(self) -> None:
        self._observers: list[EventObserver] = []

    def subscribe(self, observer: EventObserver) -> None:
        if observer not in self._observers:
            self._observers.append(observer)

    def unsubscribe(self, observer: EventObserver) -> None:
        if observer in self._observers:
            self._observers.remove(observer)

    def publish(self, db: Session, event: dict, recipients: dict[str, str]) -> list:
        """Notify every observer. One failing observer must not stop the others."""
        results = []
        errors = []
        for observer in list(self._observers):
            try:
                results.append(observer.update(db, event, recipients))
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise errors[0]
        return results


class PaymentEventObserver:
    """Observer translating payment domain events into customer notifications."""

    def __init__(self, service: NotificationService | None = None):
        self.service = service or NotificationService()

    def update(
        self,
        db: Session,
        event: dict,
        recipients: dict[str, str],
    ):
        return self.service.process_event(db, event, recipients)