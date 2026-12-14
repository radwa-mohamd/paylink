from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.billers.dependencies import get_outcome_port, get_payment_query_port
from app.database import get_db
from app.reconciliation import repository
from app.reconciliation.parser import SettlementFileError, parse_settlement_csv
from app.reconciliation.service import run_reconciliation

router = APIRouter(prefix="/reconciliation", tags=["reconciliation"])


class ReviewBody(BaseModel):
    review_status: Literal["OPEN", "REVIEWED"]


@router.post("/settlement-files", status_code=201)
async def import_settlement_file(
    request: Request, biller_id: int, file_date: date, db=Depends(get_db)
):
    """Import a settlement file (CSV: reference,amount,status) sent as the request body."""
    raw = await request.body()

    def work():
        try:
            rows = parse_settlement_csv(raw.decode("utf-8-sig"))
        except (SettlementFileError, UnicodeDecodeError) as error:
            raise HTTPException(422, str(error)) from error
        if not repository.biller_exists(db, biller_id):
            raise HTTPException(404, "biller not found")
        file_id = repository.save_settlement_file(db, biller_id, file_date, rows)
        db.commit()
        return {"file_id": file_id, "total_rows": len(rows)}

    return await run_in_threadpool(work)


@router.post("/settlement-files/{file_id}/run", status_code=201)
def run_file(
    file_id: int,
    db=Depends(get_db),
    query_port=Depends(get_payment_query_port),
    outcome_port=Depends(get_outcome_port),
):
    """Compare the file with PayLink's payments and resolve Unknown payments."""
    file = repository.get_file(db, file_id, for_update=True)
    if file is None:
        raise HTTPException(404, "settlement file not found")
    if file["status"] == "RECONCILED":
        raise HTTPException(409, "this file was already reconciled")
    try:
        report_id = run_reconciliation(db, file_id, query_port, outcome_port)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(409, "this file was already reconciled") from error
    return {"report_id": report_id}


@router.get("/reports/{report_id}")
def read_report(report_id: int, db=Depends(get_db)):
    report = repository.get_report(db, report_id)
    if report is None:
        raise HTTPException(404, "report not found")
    return report


@router.get("/differences")
def list_differences(review_status: Literal["OPEN", "REVIEWED"] | None = Query(None), db=Depends(get_db)):
    return repository.list_differences(db, review_status=review_status)


@router.patch("/differences/{difference_id}")
def review_difference(difference_id: int, body: ReviewBody, db=Depends(get_db)):
    row = repository.review_difference(db, difference_id, body.review_status)
    if row is None:
        raise HTTPException(404, "difference not found")
    db.commit()
    return row
