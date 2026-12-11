from decimal import Decimal

from sqlalchemy import text

from app.database import SessionLocal

MIN_AMOUNT = Decimal("5.00")
MAX_AMOUNT = Decimal("10000.00")

CATALOG = [
    {
        "biller": "ElectroCo",
        "service": "Electricity",
        "fields": ["meter number"],
        "fee": {"fee_type": "FIXED", "fixed_amount": Decimal("2.50")},
    },
    {
        "biller": "AquaCo",
        "service": "Water",
        "fields": ["account number"],
        "fee": {"fee_type": "FIXED", "fixed_amount": Decimal("2.50")},
    },
    {
        "biller": "TopUpNet",
        "service": "Mobile top-up",
        "fields": ["phone number"],
        "fee": {
            "fee_type": "PERCENTAGE",
            "percentage": Decimal("1.5"),
            "minimum_fee": Decimal("1.00"),
        },
    },
    {
        "biller": "NetCo",
        "service": "Internet",
        "fields": ["subscriber number"],
        "fee": {
            "fee_type": "TIERED",
            "threshold_amount": Decimal("200.00"),
            "fee_below_threshold": Decimal("2.00"),
            "fee_above_threshold": Decimal("4.00"),
        },
    },
]

FEE_COLUMNS = (
    "fixed_amount",
    "percentage",
    "minimum_fee",
    "threshold_amount",
    "fee_below_threshold",
    "fee_above_threshold",
)


def seed(db):
    """Insert the billers, services, input fields and fee rules. Safe to run twice."""
    for item in CATALOG:
        biller_id = db.execute(
            text(
                "INSERT INTO billers (name) VALUES (:name) "
                "ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name "
                "RETURNING biller_id"
            ),
            {"name": item["biller"]},
        ).scalar_one()

        service_id = db.execute(
            text("SELECT service_id FROM services WHERE biller_id = :b AND name = :n"),
            {"b": biller_id, "n": item["service"]},
        ).scalar()
        if service_id is None:
            service_id = db.execute(
                text(
                    "INSERT INTO services (biller_id, name, min_amount, max_amount) "
                    "VALUES (:b, :n, :min, :max) RETURNING service_id"
                ),
                {"b": biller_id, "n": item["service"], "min": MIN_AMOUNT, "max": MAX_AMOUNT},
            ).scalar_one()

        for field_name in item["fields"]:
            exists = db.execute(
                text(
                    "SELECT 1 FROM service_input_fields "
                    "WHERE service_id = :s AND field_name = :f"
                ),
                {"s": service_id, "f": field_name},
            ).first()
            if exists is None:
                db.execute(
                    text(
                        "INSERT INTO service_input_fields (service_id, field_name) "
                        "VALUES (:s, :f)"
                    ),
                    {"s": service_id, "f": field_name},
                )

        has_rule = db.execute(
            text("SELECT 1 FROM fee_rules WHERE service_id = :s"), {"s": service_id}
        ).first()
        if has_rule is None:
            params = {"s": service_id, "fee_type": item["fee"]["fee_type"]}
            for column in FEE_COLUMNS:
                params[column] = item["fee"].get(column)
            db.execute(
                text(
                    "INSERT INTO fee_rules (service_id, fee_type, fixed_amount, percentage, "
                    "minimum_fee, threshold_amount, fee_below_threshold, fee_above_threshold) "
                    "VALUES (:s, :fee_type, :fixed_amount, :percentage, :minimum_fee, "
                    ":threshold_amount, :fee_below_threshold, :fee_above_threshold)"
                ),
                params,
            )


def main():
    db = SessionLocal()
    try:
        seed(db)
        db.commit()
    finally:
        db.close()


if __name__ == "__main__":
    main()