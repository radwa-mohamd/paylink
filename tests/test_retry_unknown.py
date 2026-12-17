from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.billers.base import BillerResult, Outcome
from app.billers.factory import UnknownBiller
from app.billers.retry import cancel_retries, run_due_retries, schedule_retries
from tests.helpers import FakeOutcomePort

T0 = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


class FakeAdapter:
    def __init__(self, outcome):
        self.outcome = outcome
        self.asked = []

    def query_status(self, reference):
        self.asked.append(reference)
        return BillerResult(self.outcome)


class FakeFactory:
    def __init__(self, adapter):
        self.adapter = adapter

    def for_biller(self, code):
        return self.adapter


def attempts(db, payment_id):
    return db.execute(
        text(
            "SELECT attempt_no, scheduled_at, outcome FROM retry_attempts "
            "WHERE payment_id = :p ORDER BY attempt_no"
        ),
        {"p": payment_id},
    ).all()


def test_three_attempts_are_scheduled_after_1_5_and_15_minutes(db):
    schedule_retries(db, 901, "PL-901", "electroco", now=T0)

    rows = attempts(db, 901)

    assert [r.attempt_no for r in rows] == [1, 2, 3]
    assert [r.scheduled_at - T0 for r in rows] == [
        timedelta(minutes=1),
        timedelta(minutes=5),
        timedelta(minutes=15),
    ]


def test_nothing_runs_before_the_first_delay(db):
    schedule_retries(db, 902, "PL-902", "electroco", now=T0)
    adapter = FakeAdapter(Outcome.NO_ANSWER)

    ran = run_due_retries(db, T0 + timedelta(seconds=30), FakeFactory(adapter), FakeOutcomePort())

    assert ran == 0
    assert adapter.asked == []


def test_a_definite_answer_is_reported_and_stops_later_attempts(db):
    schedule_retries(db, 903, "PL-903", "electroco", now=T0)
    adapter = FakeAdapter(Outcome.CONFIRMED)
    port = FakeOutcomePort()

    run_due_retries(db, T0 + timedelta(minutes=1), FakeFactory(adapter), port)
    run_due_retries(db, T0 + timedelta(minutes=20), FakeFactory(adapter), port)

    assert [(ref, r.outcome) for ref, r in port.calls] == [("PL-903", Outcome.CONFIRMED)]
    assert adapter.asked == ["PL-903"]
    assert [r.outcome for r in attempts(db, 903)] == ["CONFIRMED", "SKIPPED", "SKIPPED"]


def test_still_no_answer_after_three_attempts_waits_for_reconciliation(db):
    schedule_retries(db, 904, "PL-904", "electroco", now=T0)
    adapter = FakeAdapter(Outcome.NO_ANSWER)
    port = FakeOutcomePort()

    for minutes in (1, 5, 15):
        run_due_retries(db, T0 + timedelta(minutes=minutes), FakeFactory(adapter), port)
    ran_again = run_due_retries(db, T0 + timedelta(hours=1), FakeFactory(adapter), port)

    assert port.calls == []
    assert len(adapter.asked) == 3
    assert ran_again == 0
    assert [r.outcome for r in attempts(db, 904)] == ["NO_ANSWER"] * 3


def test_scheduling_twice_for_the_same_payment_plans_only_one_series(db):
    assert schedule_retries(db, 905, "PL-905", "electroco", now=T0) is True
    assert schedule_retries(db, 905, "PL-905", "electroco", now=T0) is False

    assert len(attempts(db, 905)) == 3


def test_pending_attempts_can_be_cancelled(db):
    schedule_retries(db, 906, "PL-906", "electroco", now=T0)

    assert cancel_retries(db, 906, T0 + timedelta(seconds=10)) == 3
    assert [r.outcome for r in attempts(db, 906)] == ["SKIPPED"] * 3
    assert cancel_retries(db, 906, T0 + timedelta(seconds=20)) == 0


def test_a_biller_without_an_adapter_does_not_block_the_queue(db):
    class NoAdapters:
        def for_biller(self, code):
            raise UnknownBiller(code)

    schedule_retries(db, 907, "PL-907", "netco", now=T0)
    port = FakeOutcomePort()

    ran = run_due_retries(db, T0 + timedelta(minutes=1), NoAdapters(), port)

    assert ran == 1
    assert port.calls == []
    assert attempts(db, 907)[0].outcome == "UNKNOWN_BILLER"
