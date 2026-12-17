# Pattern note: Chain of Responsibility (fraud checks)

Owner: Habiba (Role 2 — Payment Processing & Fraud Checks).  
Code: `app/payments/fraud.py`. Tests: `tests/test_fraud_chain.py`.

## 1. The Fraud-Check Problem

Before holding wallet funds or calling an external biller, PayLink must evaluate multiple independent security and business rules from Section 2.6 of the brief (`FR-18`, `FR-19`):
1. Reject permanently blocked accounts (`BLOCKED`) or accounts under an active temporary 10-minute velocity block.
2. Enforce single-payment minimum and maximum limits (`5.00` to `10,000.00` EGP).
3. Enforce daily payment limits (`5,000.00` EGP for `BASIC`, `30,000.00` EGP for `VERIFIED`, reusing `DAILY_LIMITS` from `app/wallet/limits.py`).
4. Enforce the velocity rule: more than 5 attempts in 60 seconds triggers a 10-minute temporary block.

The checks must run in a predictable priority order, stop immediately when any check rejects the request (short-circuiting later handlers), and avoid coupling directly to SQLAlchemy or FastAPI so rules can be unit-tested cleanly.

## 2. Why Chain of Responsibility Was Selected

Chain of Responsibility represents each fraud rule as a focused handler (`FraudHandler` subclass) linked in order via `.set_next(...)`. Any handler either returns a structured rejection (`FraudCheckResult(allowed=False, ...)`) and stops the chain, or delegates to the next handler. Rules can be tested, reordered, configured, or extended with new handlers without rewriting a monolithic validation function.

## 3. Handler Classes and Execution Order

In `app/payments/fraud.py`, `build_default_fraud_chain(...)` assembles the pipeline in this order:

1. **`BlockedAccountHandler`:**
   - Rejects `account_status == "BLOCKED"` (`code="ACCOUNT_BLOCKED"`). Permanent block takes precedence over any temporary block.
   - Rejects active temporary blocks where `now < blocked_until` (`code="ACCOUNT_TEMPORARILY_BLOCKED"`, returning `block_until`).
2. **`SinglePaymentLimitHandler`:**
   - Rejects `amount < min_amount` or `amount > max_amount` (`5.00`–`10,000.00` EGP by default; `code="SINGLE_PAYMENT_LIMIT_EXCEEDED"`).
3. **`DailyLimitHandler`:**
   - Uses `DAILY_LIMITS` from `app/wallet/limits.py` (or a validated custom mapping), validates that `verification_level` is known, and rejects `daily_used + amount > limit` (`code="DAILY_LIMIT_EXCEEDED"`).
4. **`VelocityHandler`:**
   - Counts timestamps in `recent_attempt_timestamps` within `[now - timedelta(seconds=60), now]` (ignoring older and future timestamps).
   - When `attempts_in_window >= max_attempts` (5 prior attempts, making the current submission the 6th), rejects with `code="VELOCITY_LIMIT_EXCEEDED"` and `block_until = now + timedelta(minutes=10)`.

## 4. How Rejection Stops Further Processing

`FraudHandler.handle(self, request: FraudCheckRequest) -> FraudCheckResult`:
- Pins `now` once at chain entry (`if request.now is None: request = replace(request, now=datetime.now(UTC))`) so every handler evaluates the exact same timestamp.
- Calls `rejection = self._check(request)`.
- If `rejection is not None`, immediately returns `rejection` **without** invoking `self._next.handle(request)`.
- In `PaymentService.prepare_payment` (`app/payments/service.py`), a rejected `FraudCheckResult` transitions the reserved payment to `Rejected` and exits before calling `hold_funds(...)` or contacting any biller.

## 5. Relevant Tests (`tests/test_fraud_chain.py`)

- **Chain short-circuiting & clock pinning:**
  - `test_valid_request_passes_entire_chain`
  - `test_rejection_stops_chain_and_skips_later_handlers` (uses `SpyHandler` after each handler)
  - `test_single_evaluation_time_is_pinned_across_chain_when_now_is_none`
- **Account blocks:**
  - `test_permanently_blocked_account_is_rejected`
  - `test_permanent_block_takes_precedence_over_temporary_block`
  - `test_active_temporary_block_is_rejected_until_expiry`
  - `test_expired_temporary_block_allows_normal_checks`
- **Limits & velocity boundaries:**
  - `test_single_payment_boundary_values_are_allowed` / `test_single_payment_out_of_range_is_rejected`
  - `test_daily_limit_exact_cent_boundaries_and_excess`
  - `test_custom_daily_limits_override`
  - `test_velocity_allows_up_to_five_attempts_in_window`
  - `test_velocity_rejects_sixth_attempt_within_60_seconds_and_sets_10_min_block`
  - `test_velocity_ignores_attempts_older_than_60_seconds_and_future_timestamps`
- **Input & configuration validation:**
  - `test_naive_datetimes_are_rejected_with_value_error`
  - `test_non_decimal_monetary_values_are_rejected` / `test_non_finite_or_negative_monetary_values_are_rejected`
  - `test_case_insensitive_and_whitespace_inputs_are_normalized`
  - `test_invalid_or_missing_account_status_raises_value_error` / `test_missing_verification_level_raises_value_error` / `test_unknown_verification_level_raises_value_error_in_daily_limit_handler`
  - `test_velocity_handler_rejects_invalid_configuration` / `test_single_payment_limit_handler_rejects_invalid_configuration`

Database-backed velocity, daily-limit, and temporary-block persistence are additionally verified in `tests/test_payment_service.py` and `tests/test_payment_postgres_integration.py` (including `test_fraud_velocity_and_insufficient_funds_reject_without_hold_or_biller_call`, `test_daily_limit_rejection_and_cairo_midnight_rollover`, and `test_pg_temporary_block_on_conflict_and_customer_profile_queries`).

## 6. Code Before and Design Evolution (Evidence-Based)

In Git history, `app/payments/fraud.py` was introduced directly using Chain of Responsibility in commit `ca9008c` (there is no earlier procedural fraud-check commit in the repository).

An illustrative example of the monolithic alternative that was avoided (never committed):

```python
def run_fraud_checks(customer, amount: Decimal, daily_used: Decimal, attempts: list[datetime]) -> bool:
    if customer.status == "BLOCKED":
        return False
    elif amount < Decimal("5.00") or amount > Decimal("10000.00"):
        return False
    elif daily_used + amount > DAILY_LIMITS[customer.verification_level]:
        return False
    elif len([t for t in attempts if ...]) >= 5:
        return False
    return True
```

Within `app/payments/fraud.py`, the actual implementation evolved across three stages:
- **First draft:** Relied on caller-provided values without full normalization/finiteness checks and evaluated `datetime.now(UTC)` inside individual checks.
- **Hardened implementation:** Added strict `__post_init__` validation on `FraudCheckRequest` (finite non-negative `Decimal`s, timezone-aware `datetime`s, `.strip().upper()` normalization and allowlist validation for `account_status`), constructor validation on `SinglePaymentLimitHandler` and `VelocityHandler`, and single-timestamp pinning inside `FraudHandler.handle`.
- **Environment configuration pass:** Added `load_fraud_config()` (`FraudConfig`) so single-payment limits (`PAYMENT_MIN_AMOUNT`, `PAYMENT_MAX_AMOUNT`), daily limits (`PAYMENT_DAILY_LIMIT_BASIC`, `PAYMENT_DAILY_LIMIT_VERIFIED` falling back to Role 1's `app/wallet/limits.py`), and velocity rules (`PAYMENT_VELOCITY_MAX_ATTEMPTS`, `PAYMENT_VELOCITY_WINDOW_SECONDS`, `PAYMENT_VELOCITY_BLOCK_MINUTES`) are read from configuration while preserving Brief Section 2.6 defaults (`5.00`, `10000.00`, `5000.00`/`30000.00`, `5`, `60s`, `10m`), and `PaymentService.prepare_payment` shares `load_fraud_config().window_seconds`.

## 7. Advantages and Trade-Offs

- **Advantages:** Clean short-circuit ordering (cheap account status check before daily/velocity checks), zero DB/HTTP dependencies in `fraud.py`, deterministic unit testing with injected `FraudCheckRequest`, and environment-overridable limits with shared `DAILY_LIMITS` defaults from Role 1 (`app/wallet/limits.py`).
- **Trade-Offs:** Passing pre-fetched data via `FraudCheckRequest` keeps handlers pure, but means `PaymentService` acquires the customer row lock upfront via `get_customer_wallet_contact(..., for_update=True)` and reads `get_customer_fraud_profile(..., for_update=False)` (without acquiring a second lock), `daily_used`, and `recent_attempt_timestamps` before calling the chain—even if `BlockedAccountHandler` would reject the request. Additionally, provisional rules (excluding fees from `daily_used`, counting `DAILY_USAGE_STATES` including `FundsHeld`/`SentToBiller`/`Unknown` toward daily limits, and passing `include_rejected=True` to count rejected non-replayed attempts toward velocity) are controlled via explicit code-level constants/parameters and documented in `docs/part-2.md` for team alignment.

## 8. AI Assistance, Final Code, and Critical Evaluation

Based on the Phase 2 implementation and review iterations recorded in `docs/prompt-log.md` (Entries 5 & 10; exact pre-commit chat text is summarized from session history):
- **Prompt (summary) & answer:** AI was asked to implement Fraud Checks using Chain of Responsibility in `app/payments/fraud.py` via TDD (`tests/test_fraud_chain.py` first) for blocked accounts, `[5, 10000]` bounds, `BASIC`/`VERIFIED` daily limits, and the 5-in-60s / 10-minute velocity block. It generated `BlockedAccountHandler -> SinglePaymentLimitHandler -> DailyLimitHandler -> VelocityHandler`, `FraudCheckRequest`, `FraudCheckResult`, and `build_default_fraud_chain`.
- **Accepted:** Abstract `FraudHandler` chain structure, `BlockedAccountHandler -> SinglePaymentLimitHandler -> DailyLimitHandler -> VelocityHandler` ordering, and reuse of `app.wallet.limits.DAILY_LIMITS`.
- **Critiqued & fixed after review:**
  1. **Evaluation clock drift:** Different handlers calling `datetime.now()` independently could cause boundary drift across checks — fixed by pinning `request.now` once at `FraudHandler.handle` entry and rejecting naive datetimes.
  2. **Monetary safety:** Accepting `float`, `NaN`, or `Infinity` would break exact decimal rules — fixed by enforcing `isinstance(..., Decimal)` and `.is_finite()` with non-negative checks.
  3. **Input/config validation gaps:** Unnormalized `" active "` / invalid statuses and invalid `VelocityHandler` constructor values (`bool` / `<= 0`) were rejected in review and explicitly guarded + tested.
  4. **Hardcoded limits:** Business limits were initially constants in `fraud.py` and `service.py` — fixed via `load_fraud_config()` reading validated environment variables with Section 2.6 defaults.
- **Final code structure (`app/payments/fraud.py`):**

```python
class FraudHandler(ABC):
    def handle(self, request: FraudCheckRequest) -> FraudCheckResult:
        if request.now is None:
            request = replace(request, now=datetime.now(UTC))
        rejection = self._check(request)
        if rejection is not None:
            return rejection
        if self._next is not None:
            return self._next.handle(request)
        return FraudCheckResult(allowed=True)
```

Why this is better: each rule is isolated, testable in memory, short-circuits immediately on rejection, enforces type/decimal/timezone invariants, and loads business numbers from configuration.

## 9. Repository Mapping

| Pattern | Module / Folder | Tests |
| --- | --- | --- |
| Chain of Responsibility | `app/payments/` (`fraud.py`, `service.py`, `repository.py`) | `tests/test_fraud_chain.py`, `tests/test_payment_service.py`, `tests/test_payment_postgres_integration.py` |

Detailed file breakdown:
- Handlers, `FraudConfig` / `load_fraud_config`, & chain builder: `app/payments/fraud.py`
- Daily limit defaults (Role 1): `app/wallet/limits.py`
- Orchestration & persistence integration: `app/payments/service.py`, `app/payments/repository.py`
- Unit & env-config tests: `tests/test_fraud_chain.py`
