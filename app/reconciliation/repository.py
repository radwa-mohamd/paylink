from sqlalchemy import text

from app.reconciliation.models import SettlementRow


def biller_exists(db, biller_id) -> bool:
    return db.execute(
        text("SELECT 1 FROM billers WHERE biller_id = :id"), {"id": biller_id}
    ).first() is not None


def save_settlement_file(db, biller_id, file_date, rows) -> int:
    file_id = db.execute(
        text(
            "INSERT INTO settlement_files (biller_id, file_date) "
            "VALUES (:biller_id, :file_date) RETURNING settlement_file_id"
        ),
        {"biller_id": biller_id, "file_date": file_date},
    ).scalar_one()
    if rows:
        db.execute(
            text(
                "INSERT INTO settlement_rows (settlement_file_id, biller_reference, amount, status) "
                "VALUES (:f, :ref, :amount, :status)"
            ),
            [{"f": file_id, "ref": r.reference, "amount": r.amount, "status": r.status} for r in rows],
        )
    return file_id


def get_file(db, file_id, for_update=False):
    lock = " FOR UPDATE" if for_update else ""
    file = db.execute(
        text(
            "SELECT settlement_file_id, biller_id, file_date, status FROM settlement_files "
            "WHERE settlement_file_id = :id" + lock
        ),
        {"id": file_id},
    ).mappings().first()
    if file is None:
        return None
    rows = db.execute(
        text(
            "SELECT biller_reference, amount, status FROM settlement_rows "
            "WHERE settlement_file_id = :id ORDER BY settlement_row_id"
        ),
        {"id": file_id},
    ).all()
    return {**file, "rows": [SettlementRow(r.biller_reference, r.amount, r.status) for r in rows]}


def mark_matched(db, file_id, payment_ids_by_reference) -> None:
    if payment_ids_by_reference:
        db.execute(
            text(
                "UPDATE settlement_rows SET matched_payment_id = :pid "
                "WHERE settlement_file_id = :f AND biller_reference = :ref"
            ),
            [{"f": file_id, "ref": ref, "pid": pid} for ref, pid in payment_ids_by_reference.items()],
        )


def save_report(db, file_id, total_rows, differences) -> int:
    report_id = db.execute(
        text(
            "INSERT INTO reconciliation_reports (settlement_file_id, total_rows, total_differences) "
            "VALUES (:f, :rows, :diffs) RETURNING report_id"
        ),
        {"f": file_id, "rows": total_rows, "diffs": len(differences)},
    ).scalar_one()
    if differences:
        db.execute(
            text(
                "INSERT INTO reconciliation_differences (report_id, payment_id, biller_reference, type) "
                "VALUES (:r, :pid, :ref, :type)"
            ),
            [{"r": report_id, "pid": d.payment_id, "ref": d.reference, "type": d.type} for d in differences],
        )
    db.execute(
        text("UPDATE settlement_files SET status = 'RECONCILED' WHERE settlement_file_id = :f"),
        {"f": file_id},
    )
    return report_id


def get_report(db, report_id):
    report = db.execute(
        text(
            "SELECT report_id, settlement_file_id, run_at, total_rows, total_differences "
            "FROM reconciliation_reports WHERE report_id = :id"
        ),
        {"id": report_id},
    ).mappings().first()
    if report is None:
        return None
    return {**report, "differences": list_differences(db, report_id=report_id)}


def list_differences(db, review_status=None, report_id=None):
    rows = db.execute(
        text(
            "SELECT difference_id, report_id, payment_id, biller_reference, type, review_status "
            "FROM reconciliation_differences "
            "WHERE (CAST(:status AS text) IS NULL OR review_status = :status) "
            "AND (CAST(:report AS integer) IS NULL OR report_id = :report) "
            "ORDER BY difference_id"
        ),
        {"status": review_status, "report": report_id},
    ).mappings().all()
    return [dict(r) for r in rows]


def review_difference(db, difference_id, review_status):
    row = db.execute(
        text(
            "UPDATE reconciliation_differences SET review_status = :s WHERE difference_id = :id "
            "RETURNING difference_id, report_id, payment_id, biller_reference, type, review_status"
        ),
        {"s": review_status, "id": difference_id},
    ).mappings().first()
    return dict(row) if row else None
