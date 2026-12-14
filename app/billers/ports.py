"""Interfaces this module needs from Payment Processing.

Payment Processing owns the payment state machine and implements these.
Biller Integration and Reconciliation only report what they learned.
"""
from datetime import date
from typing import Protocol

from app.billers.base import BillerResult
from app.reconciliation.models import PaymentRecord


class PaymentOutcomePort(Protocol):
    def report_outcome(self, reference: str, result: BillerResult) -> None:
        """Tell Payment Processing what the biller said about a payment."""


class PaymentQueryPort(Protocol):
    def payments_for(self, biller_id: int, day: date) -> list[PaymentRecord]:
        """Payments sent to this biller on that day, with their current state."""
