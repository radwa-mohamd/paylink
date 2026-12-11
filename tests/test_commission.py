from decimal import Decimal

from app.fees.commission import calculate_commission


def test_commission_is_40_percent_of_the_fee():
    assert calculate_commission(Decimal("2.50")) == Decimal("1.00")


def test_commission_of_a_percentage_fee():
    assert calculate_commission(Decimal("3.00")) == Decimal("1.20")


def test_commission_is_zero_when_a_promotion_makes_the_fee_zero():
    assert calculate_commission(Decimal("0.00")) == Decimal("0.00")