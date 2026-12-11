from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

TWO_PLACES = Decimal("0.01")


def _money(value):
    """Round to 2 decimal places, half up."""
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class FixedFee:
    amount: Decimal

    def fee(self, payment_amount):
        return _money(self.amount)


@dataclass(frozen=True)
class PercentageFee:
    percent: Decimal
    minimum: Decimal

    def fee(self, payment_amount):
        calculated = _money(payment_amount * self.percent / Decimal("100"))
        return max(calculated, _money(self.minimum))


@dataclass(frozen=True)
class TieredFee:
    threshold: Decimal
    low: Decimal
    high: Decimal

    def fee(self, payment_amount):
        if payment_amount <= self.threshold:
            return _money(self.low)
        return _money(self.high)


@dataclass(frozen=True)
class Promotion:
    biller: str
    start_date: date
    end_date: date

    def applies(self, biller, on_date):
        return biller == self.biller and self.start_date <= on_date <= self.end_date


def calculate_fee(strategy, amount, biller, on_date, promotion=None):
    """Return the service fee. A running promotion for this biller makes it zero."""
    if promotion is not None and promotion.applies(biller, on_date):
        return Decimal("0.00")
    return strategy.fee(amount)