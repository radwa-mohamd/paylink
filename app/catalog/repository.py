from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import text

from app.fees.strategies import (
    FixedFee,
    PercentageFee,
    Promotion,
    TieredFee,
    calculate_fee,
)


@dataclass(frozen=True)
class Service:
    service_id: int
    biller_id: int
    biller_name: str
    name: str
    min_amount: Decimal
    max_amount: Decimal
    is_active: bool


def get_service(db, service_id):
    """Return the service with its limits and biller, or None if it does not exist.

    is_active is False when the service or its biller is disabled.
    """
    row = db.execute(
        text(
            "SELECT s.service_id, s.biller_id, b.name AS biller_name, s.name, "
            "s.min_amount, s.max_amount, (s.is_active AND b.is_active) AS is_active "
            "FROM services s JOIN billers b ON b.biller_id = s.biller_id "
            "WHERE s.service_id = :s"
        ),
        {"s": service_id},
    ).first()
    if row is None:
        return None
    return Service(
        service_id=row.service_id,
        biller_id=row.biller_id,
        biller_name=row.biller_name,
        name=row.name,
        min_amount=row.min_amount,
        max_amount=row.max_amount,
        is_active=row.is_active,
    )


def get_fee_strategy(db, service_id, on_date):
    """Build the fee strategy of a service from its fee_rules row."""
    row = db.execute(
        text(
            "SELECT fee_type, fixed_amount, percentage, minimum_fee, threshold_amount, "
            "fee_below_threshold, fee_above_threshold FROM fee_rules "
            "WHERE service_id = :s "
            "AND (effective_from IS NULL OR effective_from <= :d) "
            "AND (effective_to IS NULL OR effective_to >= :d) "
            "ORDER BY effective_from DESC NULLS LAST LIMIT 1"
        ),
        {"s": service_id, "d": on_date},
    ).first()
    if row is None:
        raise LookupError(f"No fee rule for service {service_id}")
    if row.fee_type == "FIXED":
        return FixedFee(row.fixed_amount)
    if row.fee_type == "PERCENTAGE":
        return PercentageFee(row.percentage, row.minimum_fee or Decimal("0"))
    if row.fee_type == "TIERED":
        return TieredFee(
            row.threshold_amount, row.fee_below_threshold, row.fee_above_threshold
        )
    raise LookupError(f"Unknown fee type {row.fee_type}")


def get_promotion(db, biller_id, biller_name, on_date):
    """Return the running promotion of a biller, or None."""
    row = db.execute(
        text(
            "SELECT start_date, end_date FROM promotions "
            "WHERE biller_id = :b AND is_active "
            "AND start_date <= :d AND end_date >= :d LIMIT 1"
        ),
        {"b": biller_id, "d": on_date},
    ).first()
    if row is None:
        return None
    return Promotion(biller=biller_name, start_date=row.start_date, end_date=row.end_date)


def quote_fee(db, service_id, amount, on_date):
    """The service fee for a payment, read from the database (promotion included)."""
    service = get_service(db, service_id)
    if service is None:
        raise LookupError(f"Service {service_id} not found")
    strategy = get_fee_strategy(db, service_id, on_date)
    promotion = get_promotion(db, service.biller_id, service.biller_name, on_date)
    return calculate_fee(strategy, amount, service.biller_name, on_date, promotion)