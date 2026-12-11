from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.catalog.repository import get_service, quote_fee
from app.database import get_db

router = APIRouter(tags=["biller catalog"])

Money = Decimal


class InputField(BaseModel):
    field_name: str
    is_required: bool = True
    data_type: str = "string"


class BillerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class BillerUpdate(BaseModel):
    name: str | None = None
    is_active: bool | None = None


class ServiceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    min_amount: Money = Field(gt=0, max_digits=12, decimal_places=2)
    max_amount: Money = Field(gt=0, max_digits=12, decimal_places=2)
    input_fields: list[InputField] = []


class ServiceUpdate(BaseModel):
    min_amount: Money | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    max_amount: Money | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    is_active: bool | None = None


@router.get("/billers")
def list_billers(db: Session = Depends(get_db)):
    """Active billers with their active services and required input fields."""
    billers = db.execute(
        text("SELECT biller_id, name FROM billers WHERE is_active ORDER BY biller_id")
    ).all()
    result = []
    for biller in billers:
        services = db.execute(
            text(
                "SELECT service_id, name, min_amount, max_amount FROM services "
                "WHERE biller_id = :b AND is_active ORDER BY service_id"
            ),
            {"b": biller.biller_id},
        ).all()
        service_items = []
        for service in services:
            fields = db.execute(
                text(
                    "SELECT field_name, is_required, data_type FROM service_input_fields "
                    "WHERE service_id = :s ORDER BY field_id"
                ),
                {"s": service.service_id},
            ).all()
            service_items.append(
                {
                    "service_id": service.service_id,
                    "name": service.name,
                    "min_amount": str(service.min_amount),
                    "max_amount": str(service.max_amount),
                    "input_fields": [
                        {
                            "field_name": f.field_name,
                            "is_required": f.is_required,
                            "data_type": f.data_type,
                        }
                        for f in fields
                    ],
                }
            )
        result.append(
            {"biller_id": biller.biller_id, "name": biller.name, "services": service_items}
        )
    return result


@router.post("/admin/billers", status_code=201)
def add_biller(body: BillerCreate, db: Session = Depends(get_db)):
    """Admin: add a biller."""
    try:
        biller_id = db.execute(
            text("INSERT INTO billers (name) VALUES (:name) RETURNING biller_id"),
            {"name": body.name},
        ).scalar_one()
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A biller with this name already exists")
    return {"biller_id": biller_id, "name": body.name, "is_active": True}


@router.patch("/admin/billers/{biller_id}")
def edit_biller(biller_id: int, body: BillerUpdate, db: Session = Depends(get_db)):
    """Admin: edit a biller or disable it (is_active = false)."""
    try:
        row = db.execute(
            text(
                "UPDATE billers SET name = COALESCE(:name, name), "
                "is_active = COALESCE(:is_active, is_active), updated_at = now() "
                "WHERE biller_id = :b RETURNING biller_id, name, is_active"
            ),
            {"name": body.name, "is_active": body.is_active, "b": biller_id},
        ).first()
        if row is None:
            db.rollback()
            raise HTTPException(status_code=404, detail="Biller not found")
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="A biller with this name already exists")
    return {"biller_id": row.biller_id, "name": row.name, "is_active": row.is_active}


@router.post("/admin/billers/{biller_id}/services", status_code=201)
def add_service(biller_id: int, body: ServiceCreate, db: Session = Depends(get_db)):
    """Admin: add a service (with its required input fields) to a biller."""
    if body.min_amount > body.max_amount:
        raise HTTPException(status_code=422, detail="min_amount cannot be more than max_amount")
    found = db.execute(
        text("SELECT 1 FROM billers WHERE biller_id = :b"), {"b": biller_id}
    ).first()
    if found is None:
        raise HTTPException(status_code=404, detail="Biller not found")
    service_id = db.execute(
        text(
            "INSERT INTO services (biller_id, name, min_amount, max_amount) "
            "VALUES (:b, :name, :min, :max) RETURNING service_id"
        ),
        {"b": biller_id, "name": body.name, "min": body.min_amount, "max": body.max_amount},
    ).scalar_one()
    for field in body.input_fields:
        db.execute(
            text(
                "INSERT INTO service_input_fields "
                "(service_id, field_name, is_required, data_type) "
                "VALUES (:s, :name, :required, :type)"
            ),
            {
                "s": service_id,
                "name": field.field_name,
                "required": field.is_required,
                "type": field.data_type,
            },
        )
    db.commit()
    return {"service_id": service_id, "biller_id": biller_id, "name": body.name}


@router.patch("/admin/services/{service_id}")
def edit_service(service_id: int, body: ServiceUpdate, db: Session = Depends(get_db)):
    """Admin: change a service's limits or disable it."""
    row = db.execute(
        text(
            "UPDATE services SET min_amount = COALESCE(:min, min_amount), "
            "max_amount = COALESCE(:max, max_amount), "
            "is_active = COALESCE(:is_active, is_active) "
            "WHERE service_id = :s "
            "RETURNING service_id, min_amount, max_amount, is_active"
        ),
        {
            "min": body.min_amount,
            "max": body.max_amount,
            "is_active": body.is_active,
            "s": service_id,
        },
    ).first()
    if row is None:
        db.rollback()
        raise HTTPException(status_code=404, detail="Service not found")
    db.commit()
    return {
        "service_id": row.service_id,
        "min_amount": str(row.min_amount),
        "max_amount": str(row.max_amount),
        "is_active": row.is_active,
    }

@router.get("/services/{service_id}/fee")
def fee_quote(
    service_id: int,
    amount: Decimal = Query(gt=0),
    db: Session = Depends(get_db),
):
    """Show the fee and the total before paying (uses the promotion if it is running)."""
    service = get_service(db, service_id)
    if service is None or not service.is_active:
        raise HTTPException(status_code=404, detail="Service not found")
    if amount < service.min_amount or amount > service.max_amount:
        raise HTTPException(
            status_code=422,
            detail=f"Amount must be between {service.min_amount} and {service.max_amount}",
        )
    try:
        fee = quote_fee(db, service_id, amount, date.today())
    except LookupError:
        raise HTTPException(status_code=404, detail="No fee rule for this service")
    return {
        "service_id": service_id,
        "amount": str(amount),
        "fee": str(fee),
        "total": str(amount + fee),
    }