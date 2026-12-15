from app.billers.base import BillerResult, Outcome
from app.reconciliation import repository
from app.reconciliation.models import Difference, ReconcileResult, Resolution


def reconcile(rows, payments) -> ReconcileResult:
    """Compare a settlement file with PayLink's payments. No database here."""
    payment_by_ref = {p.reference: p for p in payments}
    file_refs = {row.reference for row in rows}
    differences: list[Difference] = []
    resolutions: list[Resolution] = []

    for row in rows:
        payment = payment_by_ref.get(row.reference)
        if payment is None:
            differences.append(Difference("UNKNOWN_TO_PAYLINK", row.reference, None))
            continue

        state = payment.state.lower()
        paid = row.status == "PAID"
        amount_differs = payment.amount != row.amount

        if state == "unknown" and paid:
            resolutions.append(Resolution(row.reference, BillerResult(Outcome.CONFIRMED)))
            if amount_differs:
                differences.append(Difference("AMOUNT", row.reference, payment.payment_id))
        elif state == "completed" and paid:
            if amount_differs:
                differences.append(Difference("AMOUNT", row.reference, payment.payment_id))
        elif not paid and state in ("failed", "refunded"):
            continue  # the biller did not take it and neither did we
        else:
            differences.append(Difference("STATUS", row.reference, payment.payment_id))

    for payment in payments:
        if payment.reference in file_refs:
            continue
        state = payment.state.lower()
        if state == "unknown":
            result = BillerResult(Outcome.REFUSED, reason_code="NOT_IN_SETTLEMENT_FILE")
            resolutions.append(Resolution(payment.reference, result))
        elif state == "completed":
            differences.append(Difference("MISSING_IN_FILE", payment.reference, payment.payment_id))

    return ReconcileResult(differences, resolutions)


def run_reconciliation(db, file_id: int, query_port, outcome_port) -> int:
    """Reconcile one imported file, report resolutions, store the report. Returns report id."""
    file = repository.get_file(db, file_id, for_update=True)
    payments = query_port.payments_for(file["biller_id"], file["file_date"])
    result = reconcile(file["rows"], payments)

    for resolution in result.resolutions:
        outcome_port.report_outcome(resolution.reference, resolution.result)

    repository.mark_matched(db, file_id, {p.reference: p.payment_id for p in payments})
    return repository.save_report(db, file_id, len(file["rows"]), result.differences)
