from decimal import Decimal

# Business rule: daily payment limits. Kept here, not inside the endpoints.
DAILY_LIMITS = {
    "BASIC": Decimal("5000.00"),
    "VERIFIED": Decimal("30000.00"),
}