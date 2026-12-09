from datetime import date
from decimal import Decimal

from app.fees.strategies import (
    FixedFee,
    PercentageFee,
    Promotion,
    TieredFee,
    calculate_fee,
)

PROMO = Promotion(
    biller="ElectroCo", start_date=date(2026, 12, 1), end_date=date(2026, 12, 7)
)
ELECTRICITY_FEE = FixedFee(Decimal("2.50"))


def test_fixed_fee():
    assert ELECTRICITY_FEE.fee(Decimal("350.00")) == Decimal("2.50")


def test_percentage_fee():
    strategy = PercentageFee(Decimal("1.5"), minimum=Decimal("1.00"))
    assert strategy.fee(Decimal("200.00")) == Decimal("3.00")


def test_percentage_fee_uses_the_minimum():
    strategy = PercentageFee(Decimal("1.5"), minimum=Decimal("1.00"))
    assert strategy.fee(Decimal("50.00")) == Decimal("1.00")


def test_percentage_fee_rounds_half_up_to_two_places():
    strategy = PercentageFee(Decimal("1.5"), minimum=Decimal("1.00"))
    assert strategy.fee(Decimal("1001.00")) == Decimal("15.02")  # exactly 15.015


def test_tiered_fee():
    strategy = TieredFee(
        threshold=Decimal("200.00"), low=Decimal("2.00"), high=Decimal("4.00")
    )
    assert strategy.fee(Decimal("150.00")) == Decimal("2.00")
    assert strategy.fee(Decimal("200.00")) == Decimal("2.00")
    assert strategy.fee(Decimal("200.01")) == Decimal("4.00")


def test_promotion_makes_the_fee_zero_for_the_chosen_biller():
    fee = calculate_fee(
        ELECTRICITY_FEE, Decimal("350.00"), "ElectroCo", date(2026, 12, 3), PROMO
    )
    assert fee == Decimal("0.00")


def test_promotion_includes_the_end_date():
    fee = calculate_fee(
        ELECTRICITY_FEE, Decimal("350.00"), "ElectroCo", date(2026, 12, 7), PROMO
    )
    assert fee == Decimal("0.00")


def test_promotion_does_not_apply_after_the_end_date():
    fee = calculate_fee(
        ELECTRICITY_FEE, Decimal("350.00"), "ElectroCo", date(2026, 12, 8), PROMO
    )
    assert fee == Decimal("2.50")


def test_promotion_does_not_apply_to_another_biller():
    fee = calculate_fee(
        ELECTRICITY_FEE, Decimal("120.00"), "AquaCo", date(2026, 12, 3), PROMO
    )
    assert fee == Decimal("2.50")