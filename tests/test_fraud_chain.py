from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.payments.fraud import (
    BlockedAccountHandler,
    DailyLimitHandler,
    FraudCheckRequest,
    FraudCheckResult,
    FraudHandler,
    SinglePaymentLimitHandler,
    VelocityHandler,
    build_default_fraud_chain,
    load_fraud_config,
)

NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
NAIVE_NOW = datetime(2026, 12, 15, 12, 0, 0)


def _request(**overrides) -> FraudCheckRequest:
    defaults = {
        "amount": Decimal("100.00"),
        "verification_level": "BASIC",
        "account_status": "ACTIVE",
        "blocked_until": None,
        "daily_used": Decimal("0.00"),
        "recent_attempt_timestamps": (),
        "now": NOW,
    }
    defaults.update(overrides)
    return FraudCheckRequest(**defaults)


class SpyHandler(FraudHandler):
    def __init__(self) -> None:
        super().__init__()
        self.called = False
        self.seen_now: datetime | None = None

    def _check(self, request: FraudCheckRequest) -> FraudCheckResult | None:
        self.called = True
        self.seen_now = request.now
        return None


def test_valid_request_passes_entire_chain():
    chain = build_default_fraud_chain()

    result = chain.handle(_request())

    assert result.allowed is True
    assert result.code is None
    assert result.reason is None
    assert result.block_until is None


def test_permanently_blocked_account_is_rejected():
    chain = build_default_fraud_chain()

    result = chain.handle(_request(account_status="BLOCKED"))

    assert result.allowed is False
    assert result.code == "ACCOUNT_BLOCKED"
    assert "blocked" in result.reason.lower()


def test_permanent_block_takes_precedence_over_temporary_block():
    chain = build_default_fraud_chain()

    result = chain.handle(
        _request(
            account_status="BLOCKED",
            blocked_until=NOW + timedelta(minutes=5),
        )
    )

    assert result.allowed is False
    assert result.code == "ACCOUNT_BLOCKED"
    assert result.block_until is None


def test_active_temporary_block_is_rejected_until_expiry():
    chain = build_default_fraud_chain()
    one_second_left = NOW + timedelta(seconds=1)
    five_minutes_left = NOW + timedelta(minutes=5)

    assert chain.handle(_request(blocked_until=one_second_left)).code == "ACCOUNT_TEMPORARILY_BLOCKED"
    result = chain.handle(_request(blocked_until=five_minutes_left))
    assert result.allowed is False
    assert result.code == "ACCOUNT_TEMPORARILY_BLOCKED"
    assert result.block_until == five_minutes_left


def test_expired_temporary_block_allows_normal_checks():
    chain = build_default_fraud_chain()

    at_expiry = chain.handle(_request(blocked_until=NOW))
    after_expiry = chain.handle(_request(blocked_until=NOW - timedelta(seconds=1)))

    assert at_expiry.allowed is True
    assert after_expiry.allowed is True


@pytest.mark.parametrize("amount", [Decimal("5.00"), Decimal("10000.00")])
def test_single_payment_boundary_values_are_allowed(amount):
    chain = build_default_fraud_chain()

    result = chain.handle(_request(amount=amount, verification_level="VERIFIED"))

    assert result.allowed is True


@pytest.mark.parametrize("amount", [Decimal("4.99"), Decimal("0.00"), Decimal("10000.01")])
def test_single_payment_out_of_range_is_rejected(amount):
    chain = build_default_fraud_chain()

    result = chain.handle(_request(amount=amount))

    assert result.allowed is False
    assert result.code == "SINGLE_PAYMENT_LIMIT_EXCEEDED"
    assert result.reason


@pytest.mark.parametrize(
    ("level", "daily_used", "amount", "expected_allowed"),
    [
        ("BASIC", Decimal("4900.00"), Decimal("100.00"), True),
        ("BASIC", Decimal("4900.00"), Decimal("100.01"), False),
        ("BASIC", Decimal("4900.00"), Decimal("200.00"), False),
        ("VERIFIED", Decimal("29900.00"), Decimal("100.00"), True),
        ("VERIFIED", Decimal("29900.00"), Decimal("100.01"), False),
        ("VERIFIED", Decimal("29900.00"), Decimal("200.00"), False),
    ],
)
def test_daily_limit_exact_cent_boundaries_and_excess(
    level, daily_used, amount, expected_allowed
):
    chain = build_default_fraud_chain()

    result = chain.handle(
        _request(verification_level=level, daily_used=daily_used, amount=amount)
    )

    assert result.allowed is expected_allowed
    if not expected_allowed:
        assert result.code == "DAILY_LIMIT_EXCEEDED"
        assert "daily" in result.reason.lower()


def test_custom_daily_limits_override():
    chain = build_default_fraud_chain(
        daily_limits={"BASIC": Decimal("4000.00"), "VIP": Decimal("50000.00")}
    )

    basic_over = chain.handle(
        _request(
            verification_level="BASIC",
            daily_used=Decimal("3950.00"),
            amount=Decimal("50.01"),
        )
    )
    vip_allowed = chain.handle(
        _request(
            verification_level="vip",
            daily_used=Decimal("40000.00"),
            amount=Decimal("10000.00"),
        )
    )

    assert basic_over.allowed is False
    assert basic_over.code == "DAILY_LIMIT_EXCEEDED"
    assert vip_allowed.allowed is True


def test_velocity_allows_up_to_five_attempts_in_window():
    chain = build_default_fraud_chain()
    four_recent = [NOW - timedelta(seconds=s) for s in (10, 20, 30, 60)]

    # 4 prior (including one at exactly 60s) + current = 5th attempt -> allowed
    result = chain.handle(_request(recent_attempt_timestamps=four_recent))

    assert result.allowed is True


def test_velocity_rejects_sixth_attempt_within_60_seconds_and_sets_10_min_block():
    chain = build_default_fraud_chain()
    five_recent = [NOW - timedelta(seconds=s) for s in (5, 15, 25, 35, 60)]

    # 5 prior (including one at exactly 60s) + current = 6th attempt -> blocked for 10 min
    result = chain.handle(_request(recent_attempt_timestamps=five_recent))

    assert result.allowed is False
    assert result.code == "VELOCITY_LIMIT_EXCEEDED"
    assert result.block_until == NOW + timedelta(minutes=10)


def test_velocity_ignores_attempts_older_than_60_seconds_and_future_timestamps():
    chain = build_default_fraud_chain()
    attempts = [
        NOW - timedelta(seconds=61),
        NOW + timedelta(seconds=1),
        NOW - timedelta(seconds=59),
        NOW - timedelta(seconds=40),
        NOW - timedelta(seconds=20),
        NOW - timedelta(seconds=10),
    ]

    # Only 4 prior attempts fall within [NOW - 60s, NOW]; current is the 5th -> allowed
    result = chain.handle(_request(recent_attempt_timestamps=attempts))

    assert result.allowed is True


@pytest.mark.parametrize(
    ("first_handler", "failing_request"),
    [
        (BlockedAccountHandler(), _request(account_status="BLOCKED")),
        (SinglePaymentLimitHandler(), _request(amount=Decimal("4.99"))),
        (
            DailyLimitHandler(),
            _request(daily_used=Decimal("4950.00"), amount=Decimal("100.00")),
        ),
        (
            VelocityHandler(),
            _request(
                recent_attempt_timestamps=[
                    NOW - timedelta(seconds=s) for s in (1, 2, 3, 4, 5)
                ]
            ),
        ),
    ],
)
def test_rejection_stops_chain_and_skips_later_handlers(first_handler, failing_request):
    spy = SpyHandler()
    first_handler.set_next(spy)

    result = first_handler.handle(failing_request)

    assert result.allowed is False
    assert spy.called is False


def test_single_evaluation_time_is_pinned_across_chain_when_now_is_none():
    first = SpyHandler()
    second = SpyHandler()
    first.set_next(second)

    result = first.handle(_request(now=None))

    assert result.allowed is True
    assert first.seen_now is not None
    assert first.seen_now.tzinfo is not None
    assert first.seen_now == second.seen_now


@pytest.mark.parametrize(
    "kwargs",
    [
        {"now": NAIVE_NOW},
        {"blocked_until": NAIVE_NOW},
        {"recent_attempt_timestamps": [NOW, NAIVE_NOW]},
    ],
)
def test_naive_datetimes_are_rejected_with_value_error(kwargs):
    with pytest.raises(ValueError, match="timezone-aware"):
        _request(**kwargs)


@pytest.mark.parametrize("bad_decimal", [100.0, 100, "100.00", None])
def test_non_decimal_monetary_values_are_rejected(bad_decimal):
    with pytest.raises(TypeError, match="Decimal"):
        _request(amount=bad_decimal)

    with pytest.raises(TypeError, match="Decimal"):
        _request(daily_used=bad_decimal)


@pytest.mark.parametrize(
    "bad_decimal",
    [Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity"), Decimal("-0.01")],
)
def test_non_finite_or_negative_monetary_values_are_rejected(bad_decimal):
    with pytest.raises(ValueError):
        _request(amount=bad_decimal)

    with pytest.raises(ValueError):
        _request(daily_used=bad_decimal)


def test_case_insensitive_and_whitespace_inputs_are_normalized():
    chain = build_default_fraud_chain()

    allowed = chain.handle(
        _request(
            account_status=" active ",
            verification_level=" verified ",
            amount=Decimal("6000.00"),
        )
    )
    blocked = chain.handle(
        _request(account_status=" blocked ", verification_level=" basic ")
    )

    assert allowed.allowed is True
    assert blocked.allowed is False
    assert blocked.code == "ACCOUNT_BLOCKED"


@pytest.mark.parametrize("bad_status", ["", "   ", "SUSPENDED", None])
def test_invalid_or_missing_account_status_raises_value_error(bad_status):
    with pytest.raises(ValueError):
        _request(account_status=bad_status)


@pytest.mark.parametrize("bad_level", ["", "   ", None])
def test_missing_verification_level_raises_value_error(bad_level):
    with pytest.raises(ValueError):
        _request(verification_level=bad_level)


def test_unknown_verification_level_raises_value_error_in_daily_limit_handler():
    chain = build_default_fraud_chain()

    with pytest.raises(ValueError, match="Unknown verification level"):
        chain.handle(_request(verification_level="GOLD"))


@pytest.mark.parametrize(
    ("kwargs", "exc_type"),
    [
        ({"max_attempts": 0}, ValueError),
        ({"max_attempts": -1}, ValueError),
        ({"window_seconds": 0}, ValueError),
        ({"window_seconds": -5}, ValueError),
        ({"block_minutes": 0}, ValueError),
        ({"block_minutes": -10}, ValueError),
        ({"max_attempts": True}, TypeError),
        ({"window_seconds": 60.0}, TypeError),
        ({"block_minutes": "10"}, TypeError),
    ],
)
def test_velocity_handler_rejects_invalid_configuration(kwargs, exc_type):
    with pytest.raises(exc_type):
        VelocityHandler(**kwargs)


def test_single_payment_limit_handler_rejects_invalid_configuration():
    with pytest.raises(ValueError, match="min_amount"):
        SinglePaymentLimitHandler(min_amount=Decimal("100.00"), max_amount=Decimal("50.00"))

    with pytest.raises(ValueError):
        SinglePaymentLimitHandler(min_amount=Decimal("-1.00"))

    with pytest.raises(TypeError):
        SinglePaymentLimitHandler(max_amount=10000.0)


def test_load_fraud_config_defaults_and_env_overrides(monkeypatch):
    defaults = load_fraud_config()
    assert defaults.min_single_payment == Decimal("5.00")
    assert defaults.max_single_payment == Decimal("10000.00")
    assert defaults.daily_limits["BASIC"] == Decimal("5000.00")
    assert defaults.daily_limits["VERIFIED"] == Decimal("30000.00")
    assert defaults.max_attempts == 5
    assert defaults.window_seconds == 60
    assert defaults.block_minutes == 10

    monkeypatch.setenv("PAYMENT_MIN_AMOUNT", "10.00")
    monkeypatch.setenv("PAYMENT_MAX_AMOUNT", "500.00")
    monkeypatch.setenv("PAYMENT_DAILY_LIMIT_BASIC", "1000.00")
    monkeypatch.setenv("PAYMENT_DAILY_LIMIT_VERIFIED", "2500.00")
    monkeypatch.setenv("PAYMENT_VELOCITY_MAX_ATTEMPTS", "2")
    monkeypatch.setenv("PAYMENT_VELOCITY_WINDOW_SECONDS", "120")
    monkeypatch.setenv("PAYMENT_VELOCITY_BLOCK_MINUTES", "15")

    chain = build_default_fraud_chain()
    assert chain.handle(_request(amount=Decimal("9.99"))).code == "SINGLE_PAYMENT_LIMIT_EXCEEDED"
    assert (
        chain.handle(
            _request(amount=Decimal("200.00"), daily_used=Decimal("900.00"))
        ).code
        == "DAILY_LIMIT_EXCEEDED"
    )
    velocity_rejection = chain.handle(
        _request(
            amount=Decimal("100.00"),
            recent_attempt_timestamps=[NOW - timedelta(seconds=90), NOW - timedelta(seconds=30)],
        )
    )
    assert velocity_rejection.code == "VELOCITY_LIMIT_EXCEEDED"
    assert velocity_rejection.block_until == NOW + timedelta(minutes=15)


@pytest.mark.parametrize(
    ("env_name", "env_value"),
    [
        ("PAYMENT_MIN_AMOUNT", "not-a-number"),
        ("PAYMENT_MIN_AMOUNT", "-1.00"),
        ("PAYMENT_MAX_AMOUNT", "NaN"),
        ("PAYMENT_DAILY_LIMIT_BASIC", "bad"),
        ("PAYMENT_VELOCITY_MAX_ATTEMPTS", "0"),
        ("PAYMENT_VELOCITY_WINDOW_SECONDS", "abc"),
        ("PAYMENT_VELOCITY_BLOCK_MINUTES", "-5"),
    ],
)
def test_load_fraud_config_rejects_invalid_env_values(monkeypatch, env_name, env_value):
    monkeypatch.setenv(env_name, env_value)
    with pytest.raises(ValueError):
        load_fraud_config()
