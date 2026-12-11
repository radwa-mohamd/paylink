from datetime import date
from decimal import Decimal

from sqlalchemy import text

from app.catalog.repository import get_service, quote_fee
from app.catalog.seed import seed

TODAY = date(2026, 12, 20)  # outside any promotion


def _service_id(db, biller, service):
    return db.execute(
        text(
            "SELECT s.service_id FROM services s JOIN billers b "
            "ON b.biller_id = s.biller_id WHERE b.name = :b AND s.name = :s"
        ),
        {"b": biller, "s": service},
    ).scalar_one()


def test_seed_can_run_twice_without_duplicates(db):
    seed(db)
    seed(db)
    count = db.execute(
        text("SELECT count(*) FROM billers WHERE name = 'ElectroCo'")
    ).scalar_one()
    assert count == 1


def test_get_service_returns_limits_and_biller(db):
    seed(db)
    service = get_service(db, _service_id(db, "ElectroCo", "Electricity"))
    assert service.biller_name == "ElectroCo"
    assert service.min_amount == Decimal("5.00")
    assert service.max_amount == Decimal("10000.00")
    assert service.is_active


def test_get_service_returns_none_for_an_unknown_id(db):
    assert get_service(db, 999999) is None


def test_fee_is_read_from_the_database_for_each_rule(db):
    seed(db)
    electricity = _service_id(db, "ElectroCo", "Electricity")
    mobile = _service_id(db, "TopUpNet", "Mobile top-up")
    internet = _service_id(db, "NetCo", "Internet")

    assert quote_fee(db, electricity, Decimal("350.00"), TODAY) == Decimal("2.50")
    assert quote_fee(db, mobile, Decimal("200.00"), TODAY) == Decimal("3.00")
    assert quote_fee(db, mobile, Decimal("50.00"), TODAY) == Decimal("1.00")
    assert quote_fee(db, internet, Decimal("200.00"), TODAY) == Decimal("2.00")
    assert quote_fee(db, internet, Decimal("200.01"), TODAY) == Decimal("4.00")


def test_promotion_from_the_database_makes_the_fee_zero(db):
    seed(db)
    biller_id = db.execute(
        text("SELECT biller_id FROM billers WHERE name = 'ElectroCo'")
    ).scalar_one()
    db.execute(
        text(
            "INSERT INTO promotions (biller_id, start_date, end_date) "
            "VALUES (:b, '2026-12-01', '2026-12-07')"
        ),
        {"b": biller_id},
    )
    electricity = _service_id(db, "ElectroCo", "Electricity")

    assert quote_fee(db, electricity, Decimal("350.00"), date(2026, 12, 3)) == Decimal("0.00")
    assert quote_fee(db, electricity, Decimal("350.00"), date(2026, 12, 8)) == Decimal("2.50")