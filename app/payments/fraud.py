"""Chain of Responsibility for PayLink payment fraud and limit checks.

Each handler validates one rule against injected request data and stops the
chain immediately on rejection. Database queries and persistence of velocity
blocks belong to the repository/service layer, not here.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.wallet.limits import DAILY_LIMITS

DEFAULT_MIN_SINGLE_PAYMENT = Decimal("5.00")
DEFAULT_MAX_SINGLE_PAYMENT = Decimal("10000.00")
DEFAULT_VELOCITY_MAX_ATTEMPTS = 5
DEFAULT_VELOCITY_WINDOW_SECONDS = 60
DEFAULT_VELOCITY_BLOCK_MINUTES = 10
SUPPORTED_ACCOUNT_STATUSES = frozenset({"ACTIVE", "BLOCKED"})


def _validate_non_negative_decimal(value: Decimal, field_name: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must be a Decimal")
    if not value.is_finite():
        raise ValueError(f"{field_name} must be a finite Decimal")
    if value < Decimal(0):
        raise ValueError(f"{field_name} cannot be negative")
    return value


def _validate_aware_datetime(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value


def _normalize_required_str(value: str, field_name: str) -> str:
    if value is None:
        raise ValueError(f"{field_name} is required")
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a string")
    normalized = value.strip().upper()
    if not normalized:
        raise ValueError(f"{field_name} cannot be empty")
    return normalized


def _validate_positive_int(value: int, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an integer")
    if value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


@dataclass(frozen=True)
class FraudCheckRequest:
    """Inputs evaluated by the fraud chain (caller-supplied, DB-agnostic)."""

    amount: Decimal
    verification_level: str
    account_status: str = "ACTIVE"
    blocked_until: datetime | None = None
    daily_used: Decimal = Decimal("0.00")
    recent_attempt_timestamps: Sequence[datetime] = ()
    now: datetime | None = None

    def __post_init__(self) -> None:
        _validate_non_negative_decimal(self.amount, "amount")
        _validate_non_negative_decimal(self.daily_used, "daily_used")

        normalized_level = _normalize_required_str(
            self.verification_level, "verification_level"
        )
        normalized_status = _normalize_required_str(self.account_status, "account_status")
        if normalized_status not in SUPPORTED_ACCOUNT_STATUSES:
            raise ValueError(f"Unsupported account_status: {self.account_status}")

        object.__setattr__(self, "verification_level", normalized_level)
        object.__setattr__(self, "account_status", normalized_status)

        if self.now is not None:
            _validate_aware_datetime(self.now, "now")
        if self.blocked_until is not None:
            _validate_aware_datetime(self.blocked_until, "blocked_until")

        validated_attempts = tuple(
            _validate_aware_datetime(ts, "recent_attempt_timestamps")
            for ts in self.recent_attempt_timestamps
        )
        object.__setattr__(self, "recent_attempt_timestamps", validated_attempts)

    def current_time(self) -> datetime:
        return self.now if self.now is not None else datetime.now(UTC)


@dataclass(frozen=True)
class FraudCheckResult:
    """Structured outcome returned by the fraud check chain."""

    allowed: bool
    code: str | None = None
    reason: str | None = None
    block_until: datetime | None = None


class FraudHandler(ABC):
    """Base Chain of Responsibility handler for payment fraud checks."""

    def __init__(self) -> None:
        self._next: FraudHandler | None = None

    def set_next(self, handler: FraudHandler) -> FraudHandler:
        self._next = handler
        return handler

    def handle(self, request: FraudCheckRequest) -> FraudCheckResult:
        # Pin evaluation time once at the entry of the chain so all handlers see the same `now`.
        if request.now is None:
            request = replace(request, now=datetime.now(UTC))
        rejection = self._check(request)
        if rejection is not None:
            return rejection
        if self._next is not None:
            return self._next.handle(request)
        return FraudCheckResult(allowed=True)

    @abstractmethod
    def _check(self, request: FraudCheckRequest) -> FraudCheckResult | None:
        """Return a rejection FraudCheckResult, or None to pass to next handler."""


class BlockedAccountHandler(FraudHandler):
    """Rejects permanently blocked accounts and active temporary velocity blocks."""

    def _check(self, request: FraudCheckRequest) -> FraudCheckResult | None:
        if request.account_status == "BLOCKED":
            return FraudCheckResult(
                allowed=False,
                code="ACCOUNT_BLOCKED",
                reason="account blocked",
            )
        now = request.current_time()
        if request.blocked_until is not None and now < request.blocked_until:
            return FraudCheckResult(
                allowed=False,
                code="ACCOUNT_TEMPORARILY_BLOCKED",
                reason="account temporarily blocked due to rapid payment activity",
                block_until=request.blocked_until,
            )
        return None


class SinglePaymentLimitHandler(FraudHandler):
    """Rejects payments outside the configured [min_amount, max_amount] range."""

    def __init__(
        self,
        min_amount: Decimal = DEFAULT_MIN_SINGLE_PAYMENT,
        max_amount: Decimal = DEFAULT_MAX_SINGLE_PAYMENT,
    ) -> None:
        super().__init__()
        _validate_non_negative_decimal(min_amount, "min_amount")
        _validate_non_negative_decimal(max_amount, "max_amount")
        if min_amount > max_amount:
            raise ValueError("min_amount cannot be greater than max_amount")
        self.min_amount = min_amount
        self.max_amount = max_amount

    def _check(self, request: FraudCheckRequest) -> FraudCheckResult | None:
        if request.amount < self.min_amount or request.amount > self.max_amount:
            return FraudCheckResult(
                allowed=False,
                code="SINGLE_PAYMENT_LIMIT_EXCEEDED",
                reason=(
                    f"Payment amount must be between {self.min_amount} and {self.max_amount} EGP"
                ),
            )
        return None


class DailyLimitHandler(FraudHandler):
    """Rejects payments that would exceed the account verification level's daily limit."""

    def __init__(self, daily_limits: Mapping[str, Decimal] | None = None) -> None:
        super().__init__()
        raw_limits = daily_limits if daily_limits is not None else DAILY_LIMITS
        self._daily_limits: dict[str, Decimal] = {}
        for level, limit in raw_limits.items():
            normalized_level = _normalize_required_str(level, "verification_level")
            self._daily_limits[normalized_level] = _validate_non_negative_decimal(
                limit, f"daily_limits[{normalized_level}]"
            )

    def _check(self, request: FraudCheckRequest) -> FraudCheckResult | None:
        level = request.verification_level
        if level not in self._daily_limits:
            raise ValueError(f"Unknown verification level: {request.verification_level}")
        limit = self._daily_limits[level]
        if request.daily_used + request.amount > limit:
            return FraudCheckResult(
                allowed=False,
                code="DAILY_LIMIT_EXCEEDED",
                reason=f"Daily payment limit of {limit} EGP exceeded for {level} account",
            )
        return None


class VelocityHandler(FraudHandler):
    """Blocks accounts that exceed max_attempts within window_seconds."""

    def __init__(
        self,
        max_attempts: int = DEFAULT_VELOCITY_MAX_ATTEMPTS,
        window_seconds: int = DEFAULT_VELOCITY_WINDOW_SECONDS,
        block_minutes: int = DEFAULT_VELOCITY_BLOCK_MINUTES,
    ) -> None:
        super().__init__()
        self.max_attempts = _validate_positive_int(max_attempts, "max_attempts")
        self.window_seconds = _validate_positive_int(window_seconds, "window_seconds")
        self.block_minutes = _validate_positive_int(block_minutes, "block_minutes")

    def _check(self, request: FraudCheckRequest) -> FraudCheckResult | None:
        now = request.current_time()
        window_start = now - timedelta(seconds=self.window_seconds)
        attempts_in_window = sum(
            1 for ts in request.recent_attempt_timestamps if window_start <= ts <= now
        )
        if attempts_in_window >= self.max_attempts:
            block_until = now + timedelta(minutes=self.block_minutes)
            return FraudCheckResult(
                allowed=False,
                code="VELOCITY_LIMIT_EXCEEDED",
                reason=(
                    f"More than {self.max_attempts} payments in {self.window_seconds} seconds; "
                    f"account blocked for {self.block_minutes} minutes"
                ),
                block_until=block_until,
            )
        return None


def build_default_fraud_chain(
    *,
    min_amount: Decimal = DEFAULT_MIN_SINGLE_PAYMENT,
    max_amount: Decimal = DEFAULT_MAX_SINGLE_PAYMENT,
    daily_limits: Mapping[str, Decimal] | None = None,
    max_attempts: int = DEFAULT_VELOCITY_MAX_ATTEMPTS,
    window_seconds: int = DEFAULT_VELOCITY_WINDOW_SECONDS,
    block_minutes: int = DEFAULT_VELOCITY_BLOCK_MINUTES,
) -> FraudHandler:
    """Assemble the standard fraud-check Chain of Responsibility."""
    blocked = BlockedAccountHandler()
    single_limit = SinglePaymentLimitHandler(min_amount=min_amount, max_amount=max_amount)
    daily_limit = DailyLimitHandler(daily_limits=daily_limits)
    velocity = VelocityHandler(
        max_attempts=max_attempts,
        window_seconds=window_seconds,
        block_minutes=block_minutes,
    )
    blocked.set_next(single_limit).set_next(daily_limit).set_next(velocity)
    return blocked
