from decimal import ROUND_HALF_UP, Decimal

# Business rule (configuration): the agent gets 40% of the service fee.
COMMISSION_RATE = Decimal("0.40")


def calculate_commission(fee, rate=COMMISSION_RATE):
    """Return the agent commission for a payment made at an agent's terminal."""
    return (fee * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)