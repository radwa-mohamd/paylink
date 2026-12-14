from decimal import Decimal

import pytest

from app.billers.base import Outcome
from app.reconciliation.models import PaymentRecord, SettlementRow
from app.reconciliation.parser import SettlementFileError, parse_settlement_csv
from app.reconciliation.service import reconcile


def pay(ref, state, amount="100.00", payment_id=1):
    return PaymentRecord(payment_id, ref, Decimal(amount), state)


def row(ref, amount="100.00", status="PAID"):
    return SettlementRow(ref, Decimal(amount), status)


def kinds(result):
    return sorted((d.type, d.reference) for d in result.differences)


def test_matching_day_has_no_differences():
    result = reconcile([row("A")], [pay("A", "Completed")])

    assert result.differences == [] and result.resolutions == []


def test_file_lists_a_payment_paylink_has_as_failed():
    """Hard case 7: the difference is flagged for support."""
    result = reconcile([row("A")], [pay("A", "Failed", payment_id=7)])

    assert kinds(result) == [("STATUS", "A")]
    assert result.differences[0].payment_id == 7
    assert result.resolutions == []


def test_refunded_payment_listed_in_file_is_flagged():
    assert kinds(reconcile([row("A")], [pay("A", "Refunded")])) == [("STATUS", "A")]


def test_amount_difference_is_flagged():
    result = reconcile([row("A", "90.00")], [pay("A", "Completed", "100.00")])

    assert kinds(result) == [("AMOUNT", "A")]


def test_reference_unknown_to_paylink_is_flagged():
    result = reconcile([row("Z")], [])

    assert kinds(result) == [("UNKNOWN_TO_PAYLINK", "Z")]
    assert result.differences[0].payment_id is None


def test_completed_payment_missing_from_file_is_flagged():
    assert kinds(reconcile([], [pay("A", "Completed")])) == [("MISSING_IN_FILE", "A")]


def test_unknown_payment_listed_in_file_is_confirmed():
    result = reconcile([row("A")], [pay("A", "Unknown")])

    assert result.differences == []
    assert [(r.reference, r.result.outcome) for r in result.resolutions] == [
        ("A", Outcome.CONFIRMED)
    ]


def test_unknown_payment_not_in_file_is_failed():
    result = reconcile([], [pay("A", "Unknown")])

    assert result.differences == []
    assert [(r.reference, r.result.outcome) for r in result.resolutions] == [
        ("A", Outcome.REFUSED)
    ]


def test_payments_that_never_reached_the_biller_are_ignored():
    payments = [pay("A", "Rejected"), pay("B", "Initiated"), pay("C", "Failed")]

    assert reconcile([], payments).differences == []


def test_parser_reads_a_valid_file():
    rows = parse_settlement_csv("reference,amount,status\nA,100.00,PAID\nB,5.50,paid\n")

    assert rows == [row("A", "100.00"), row("B", "5.50")]


@pytest.mark.parametrize(
    "text",
    [
        "ref,amount\nA,1.00\n",  # wrong header
        "reference,amount,status\nA,abc,PAID\n",  # amount is not a number
        "reference,amount,status\nA,1.00,PAID\nA,1.00,PAID\n",  # same reference twice
        "reference,amount,status\n,1.00,PAID\n",  # empty reference
        "reference,amount,status\nA,-1.00,PAID\n",  # negative amount
    ],
)
def test_parser_rejects_a_bad_file(text):
    with pytest.raises(SettlementFileError):
        parse_settlement_csv(text)
