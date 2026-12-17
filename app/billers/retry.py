import os
from datetime import datetime, timedelta

from sqlalchemy import text

from app.billers.base import Outcome
from app.billers.factory import UnknownBiller


def retry_delays_minutes() -> list[int]:
    """Minutes after the payment became Unknown (1, 5 and 15 by the brief)."""
    raw = os.environ.get("RETRY_DELAYS_MINUTES", "1,5,15")
    return [int(part) for part in raw.split(",")]


def schedule_retries(db, payment_id, reference, biller_code, now: datetime) -> bool:
    """Plan the re-queries for a payment that just became Unknown.

    A payment becomes Unknown only once, so a second request for the same payment
    (a duplicate event) plans nothing. Returns True when the attempts were planned.
    """
    already = db.execute(
        text("SELECT 1 FROM retry_attempts WHERE payment_id = :p LIMIT 1"), {"p": payment_id}
    ).first()
    if already:
        return False
    for number, minutes in enumerate(retry_delays_minutes(), start=1):
        db.execute(
            text(
                "INSERT INTO retry_attempts "
                "(payment_id, reference, biller_code, attempt_no, scheduled_at) "
                "VALUES (:payment_id, :reference, :biller_code, :n, :at)"
            ),
            {
                "payment_id": payment_id,
                "reference": reference,
                "biller_code": biller_code,
                "n": number,
                "at": now + timedelta(minutes=minutes),
            },
        )
    return True


def cancel_retries(db, payment_id, now: datetime) -> int:
    """Stop the pending attempts of a payment that was resolved some other way."""
    result = db.execute(
        text(
            "UPDATE retry_attempts SET executed_at = :now, outcome = 'SKIPPED' "
            "WHERE payment_id = :p AND executed_at IS NULL"
        ),
        {"now": now, "p": payment_id},
    )
    return result.rowcount


class RetryUnknownCommand:
    """One planned re-query of an Unknown payment (Command pattern)."""

    def __init__(self, retry_id, payment_id, reference, biller_code):
        self.retry_id = retry_id
        self.payment_id = payment_id
        self.reference = reference
        self.biller_code = biller_code

    def execute(self, db, now, factory, port) -> None:
        try:
            adapter = factory.for_biller(self.biller_code)
        except UnknownBiller:  # no adapter for this biller: do not block the other attempts
            self._finish(db, self.retry_id, now, "UNKNOWN_BILLER")
            return
        result = adapter.query_status(self.reference)
        self._finish(db, self.retry_id, now, result.outcome.value)
        if result.outcome in (Outcome.CONFIRMED, Outcome.REFUSED):
            port.report_outcome(self.reference, result)
            db.execute(
                text(
                    "UPDATE retry_attempts SET executed_at = :now, outcome = 'SKIPPED' "
                    "WHERE payment_id = :p AND executed_at IS NULL"
                ),
                {"now": now, "p": self.payment_id},
            )

    @staticmethod
    def _finish(db, retry_id, now, outcome) -> None:
        db.execute(
            text("UPDATE retry_attempts SET executed_at = :now, outcome = :o WHERE retry_id = :id"),
            {"now": now, "o": outcome, "id": retry_id},
        )


def run_due_retries(db, now: datetime, factory, port) -> int:
    """Run every attempt that is due. Returns how many were executed.

    After the last attempt a payment that is still Unknown waits for the
    settlement file (reconciliation).
    """
    due = db.execute(
        text(
            "SELECT retry_id, payment_id, reference, biller_code FROM retry_attempts "
            "WHERE executed_at IS NULL AND scheduled_at <= :now "
            "ORDER BY scheduled_at, retry_id FOR UPDATE SKIP LOCKED"
        ),
        {"now": now},
    ).all()

    executed = 0
    answered: set[int] = set()
    for row in due:
        if row.payment_id in answered:
            continue
        command = RetryUnknownCommand(row.retry_id, row.payment_id, row.reference, row.biller_code)
        command.execute(db, now, factory, port)
        executed += 1
        outcome = db.execute(
            text("SELECT outcome FROM retry_attempts WHERE retry_id = :id"), {"id": row.retry_id}
        ).scalar_one()
        if outcome in (Outcome.CONFIRMED.value, Outcome.REFUSED.value):
            answered.add(row.payment_id)
    return executed
