# Report section: Payment Processing and Fraud Checks (Habiba — Role 2)

Owner: Habiba (Role 2).  
Patterns: [State Pattern (`docs/patterns/state-payment.md`)](patterns/state-payment.md) and [Chain of Responsibility (`docs/patterns/chain-of-responsibility-fraud.md`)](patterns/chain-of-responsibility-fraud.md).

## 1. What I Built

- **Payment Lifecycle State Machine (`app/payments/state.py`):**
  - Implemented the State design pattern with abstract `PaymentStateBehavior`, 8 concrete state classes (`InitiatedState`, `FundsHeldState`, `SentToBillerState`, `UnknownState`, `FailedState`, `CompletedState`, `RejectedState`, `RefundedState`), `InvalidStateTransition`, and `PaymentStateMachine` matching Section 2.5 of the brief and `docs/design/payment-state.mmd`.
  - Terminal states (`Completed`, `Rejected`, `Refunded`) reject all further transitions; `Unknown` cannot transition directly to `Refunded`.
- **Fraud & Limit Checks (`app/payments/fraud.py`):**
  - Implemented Chain of Responsibility (`FraudHandler` + `build_default_fraud_chain`): `BlockedAccountHandler -> SinglePaymentLimitHandler -> DailyLimitHandler -> VelocityHandler`.
  - Added `FraudConfig` / `load_fraud_config()` reading environment configuration (`PAYMENT_MIN_AMOUNT`, `PAYMENT_MAX_AMOUNT`, `PAYMENT_DAILY_LIMIT_BASIC`, `PAYMENT_DAILY_LIMIT_VERIFIED`, `PAYMENT_VELOCITY_MAX_ATTEMPTS`, `PAYMENT_VELOCITY_WINDOW_SECONDS`, `PAYMENT_VELOCITY_BLOCK_MINUTES`) with defaults matching Section 2.6 of the brief (`5.00`, `10000.00`, `BASIC`: `5000.00` / `VERIFIED`: `30000.00` from Role 1's `app/wallet/limits.py`, `5`, `60s`, `10m`), validates finite non-negative `Decimal` amounts and timezone-aware `datetime` values, pins a single evaluation clock across the chain, and stops on the first rejection.
- **Database Models & Migration (`app/payments/models.py`, `alembic/versions/0006_payments_fraud_audit.py`):**
  - Added SQLAlchemy 2.0 ORM models `Payment`, `PaymentStateHistory`, `AccountBlock`, and `AuditLog` alongside `PaymentState`.
  - Created Alembic migration `0006` (`down_revision = "0005"` after Role 1's `0005_ledger_reference_unique.py`), defining tables, foreign keys, `uq_payments_customer_idempotency` (`customer_id`, `idempotency_key`), unique `reference`, `Numeric(12, 2)` money columns, `DateTime(timezone=True)` timestamps, non-negative check constraints, and `downgrade()`.
- **Payment Repository (`app/payments/repository.py`):**
  - Caller-owned transactions (no `commit()` or `rollback()` inside repository functions).
  - Atomic idempotency reservation via `reserve_or_get_payment` (`with db.begin_nested():` `SAVEPOINT`) so duplicate-key `IntegrityError` never poisons the caller's outer transaction.
  - State transition guarding in `record_state_transition` via `PaymentStateMachine`.
  - `Africa/Cairo` calendar-day UTC conversion (`_cairo_day_bounds_utc`) for `get_daily_used` and `list_payments_for_biller_day`.
  - Concurrency-safe `set_temporary_block` (`INSERT ... ON CONFLICT (customer_id) DO UPDATE`) that never shortens an existing later velocity block.
  - Explicit locking queries (`get_customer_wallet_contact(..., for_update=True)`, `get_customer_fraud_profile(..., for_update=True)`, `get_payment_by_reference(..., for_update=True)`, and `list_stale_sent_payments(..., skip_locked=True)`).
- **Payment Orchestration & Integration Adapters (`app/payments/service.py`):**
  - `PaymentService`:
    - `inquire_bill`: normalizes `account_ref`, checks biller availability, maps malformed adapter responses/transport errors to `ServiceUnavailableError`, validates `Decimal` precision (`<= 2` decimals) and service min/max bounds, and quotes fees via Role 1's `quote_fee`.
    - `prepare_payment` (Phase 1): locks `(customers, wallets)` via `FOR UPDATE`, handles idempotent replay and conflicting-payload `IdempotencyConflictError` upfront, verifies service bounds/adapter availability/agent wallet, reserves payment, runs the fraud chain (recording `VELOCITY_BLOCK` + audit log when triggered), holds `total_amount` via Role 1's `hold_funds`, and records `FundsHeld -> SentToBiller` so the caller commits before calling external billers.
    - `call_biller` (Phase 2): executes `adapter.pay(...)` outside DB locks, mapping unexpected/transport failures safely to `BillerResult(Outcome.NO_ANSWER)`.
    - `settle_payment` / `apply_biller_outcome` (Phase 3): locks payment (`FOR UPDATE`), ignores terminal states idempotently, validates `Outcome.CONFIRMED`, `Outcome.REFUSED`, `Outcome.NO_ANSWER`, and `Outcome.ACCEPTED` via `PaymentStateMachine` **before** calling wallet operations, pre-locks customer + agent wallets in deterministic ascending `wallet_id` order (`_lock_wallets_in_order`), executes `charge_funds` + `credit_commission` or `release_funds`, writes audit logs, schedules `schedule_retries` once on `SentToBiller -> Unknown`, and constructs notification events (`payment.completed`, `payment.failed`, `payment.unknown`) carrying both `"biller"` (for Role 4 templates) and lowercase `"biller_code"` (for Role 3's `reconciliation_worker`).
    - `recover_stale_sent_payments`: moves overdue `SentToBiller` rows (`updated_at <= cutoff`) to `Unknown` via `FOR UPDATE SKIP LOCKED` and never blindly resubmits `pay()`.
    - `get_payment_details`, `block_customer`, `unblock_customer`.
  - Role 3 adapters: `PaymentOutcomePortAdapter` (registers `_queue_after_commit` `after_commit` / `after_rollback` session listeners so events publish only post-commit and never roll back committed DB work) and `PaymentQueryPortAdapter` (exposes reconciliation records).

## 2. Hard Cases Covered

| Hard Case | Coverage & Exact Test Names |
| --- | --- |
| **1. Duplicate payment requests** | `tests/test_payment_service.py::test_idempotency_replay_and_conflict_before_fraud_or_hold`, `test_invalid_agent_id_and_agent_idempotency_conflict`; `tests/test_payment_repository.py::test_reserve_or_get_payment_handles_duplicate_idempotency_without_poisoning_tx`; `tests/test_payment_postgres_integration.py::test_pg_concurrent_prepare_payment_same_idempotency_key_creates_one_payment_and_one_hold`, `test_pg_concurrent_prepare_payment_same_key_conflicting_payload_returns_conflict`, `test_pg_concurrent_reserve_or_get_payment_savepoint_race` |
| **2. Biller timeout → `Unknown`** | `tests/test_payment_state.py::test_timeout_moves_sent_to_unknown_and_later_confirms`; `tests/test_payment_service.py::test_timeout_moves_to_unknown_schedules_retries_once_and_keeps_hold`; `tests/test_payment_postgres_integration.py::test_pg_concurrent_recover_stale_sent_payments_skip_locked`, `test_pg_recover_stale_retry_scheduling_rolls_back_and_recovers` |
| **3. Biller refusal hold release (Role 2 side)** | `tests/test_payment_service.py::test_biller_refusal_releases_hold_to_refunded_and_emits_payment_failed_with_reason`, `test_unknown_payment_callback_resolves_confirmed_and_refused` |
| **4. Simultaneous payments exceeding wallet balance** | `tests/test_payment_postgres_integration.py::test_pg_concurrent_prepare_payment_prevents_wallet_overspend` (proves `available=47.50`, `held=102.50`, zero negative balances under `FOR UPDATE`) |
| **6. Duplicate confirmed callbacks** | `tests/test_payment_service.py::test_async_accepted_and_outcome_port_after_commit_and_rollback`; `tests/test_payment_postgres_integration.py::test_pg_concurrent_duplicate_confirmed_callbacks_settle_once` |

## 3. Tests and Coverage Verification

### Verified on `main` (`6273ae8` + Role 2 completion updates)
Command run across all 5 Role 2 test suites:
`python -m pytest -v --cov=app.payments --cov-report=term-missing tests/test_payment_state.py tests/test_fraud_chain.py tests/test_payment_repository.py tests/test_payment_service.py tests/test_payment_postgres_integration.py`

- **Result:** **138 passed**, **0 failed**, **0 warnings**.
  - `tests/test_payment_state.py`: 13 test functions (20 collected items including parametrization)
  - `tests/test_fraud_chain.py`: 25 test functions (63 collected items including parametrization)
  - `tests/test_payment_repository.py`: 11 tests (SQLite + Alembic)
  - `tests/test_payment_service.py`: 24 test functions (30 collected items, SQLite + Alembic)
  - `tests/test_payment_postgres_integration.py`: 14 tests (real Docker PostgreSQL: single-session rollback + multi-thread `SessionLocal` concurrency)
- **Measured `app.payments` line coverage:** **97% total** (`920` statements, `30` missed):
  - `app/payments/models.py`: **100%**
  - `app/payments/state.py`: **99%**
  - `app/payments/fraud.py`: **98%**
  - `app/payments/repository.py`: **97%**
  - `app/payments/service.py`: **94%**

### Full-Suite Run
- Full project test suite (`python -m pytest -q --cov=app --cov=workers --cov-report=term-missing`): **326 passed, 0 failed**, **92% total coverage** (`2351` statements, `182` missed; `54` upstream FastAPI/Starlette deprecation warnings only, `0` Role 2 warnings).

## 4. TDD Evidence (Honest Git History Note)

- Test suites for the State Pattern (`tests/test_payment_state.py`), Fraud Chain (`tests/test_fraud_chain.py`), Payment Service slices, and the final `biller_code`/`FraudConfig` fixes (`test_payment_unknown_event_includes_lowercase_biller_code_and_passes_reconciliation_worker`, `test_prepare_payment_uses_configured_velocity_window_from_env`, `test_load_fraud_config_*`) were written tests-first during development, with RED failures confirmed before implementation.
- However, in Git history on `main`, earlier changes were landed as combined feature commits (`ca9008c` for State + Fraud, `b08dab3` for Models + Migration + Repository + Service + Tests, `1313819` for the CI concurrency test fix) rather than separate `test: red` followed by `feat: green` commit pairs (and commit messages omitted the AI tool name).

## 5. Design Decisions & `docs/part-2.md` Open Questions

Provisional decisions implemented in Role 2 (still documented for team-wide confirmation):
- **Daily limit calculation (`bill_amount` vs `total_amount`):** `get_daily_used` sums `bill_amount` only (excluding service fees) for `Completed`, `FundsHeld`, `SentToBiller`, and `Unknown`, excluding `Rejected`, `Failed`, and `Refunded` once holds are released.
- **Velocity attempt counting:** `get_recent_attempt_timestamps` counts distinct non-replayed submissions including `Rejected` attempts (`exclude_payment_id` excludes the current payment, and `idempotency_key` deduplicates retries).
- **Business-day timezone:** Daily limits and reconciliation day queries use `Africa/Cairo` calendar days converted to UTC boundaries.
- **Idempotency key conflicts:** Reusing an `idempotency_key` with a different `service_id`, normalized `account_ref`, `bill_amount`, or `agent_id` raises `IdempotencyConflictError` (intended for HTTP `409 Conflict`).
- **Held-fund refusal events:** `Outcome.REFUSED` moves `SentToBiller`/`Unknown -> Failed -> Refunded` via `release_funds` and currently emits `"payment.failed"` with `reason` so existing Role 4 templates deliver the refusal reason; switching to `"payment.refunded"` wording needs alignment with Role 4.
- **Remaining integration outside Role 2:** Role 2's core module (`models.py`, `0006`, `state.py`, `fraud.py`, `repository.py`, `service.py`) now emits `"biller_code"` for `reconciliation_worker` and reads business limits from environment configuration, while HTTP payment endpoints (`app/payments/router.py`), mounting them in `app/main.py`, wiring `app/billers/dependencies.py` (`get_payment_query_port` currently returning `501`), consuming the `payments.biller-outcomes` RabbitMQ queue (`adr-biller-outcomes-as-events.md`), and Support/Admin routes (`FR-20`, `FR-21`, `FR-25`) remain cross-role / teammate integration items.

## 6. AI Usage and Lessons Learned

Documented in Entries 4–10 of `docs/prompt-log.md`:
- **What AI helped with:** Structuring the State classes, Fraud Chain pipeline, SQLAlchemy 2.0 ORM/migration skeletons, `PaymentService` orchestration, environment configuration, and comprehensive unit/PostgreSQL concurrency tests.
- **AI suggestions rejected or fixed (Entries 4–10 in Phase 2):**
  1. Adding an abstract `@property` and explicit `None` check to `PaymentStateBehavior`/`PaymentStateMachine` (`state.py`).
  2. Enforcing aware datetimes, pinned chain evaluation timestamp, finite `Decimal`s, status normalization, and constructor checks (`fraud.py`).
  3. Renumbering migration `0005` -> `0006`, using atomic `ON CONFLICT` velocity blocks, `SAVEPOINT` idempotency recovery, `for_update=True` fraud profile locks, and `PaymentStateMachine` guards (`repository.py`).
  4. Separating Phase 1 commit (`SentToBiller`) before external biller HTTP calls and replacing transactional outbox complexity with `_queue_after_commit` (`service.py`).
  5. Moving state validation before wallet ledger mutations, adding `Outcome.ACCEPTED` validation, scoping malformed adapter response errors, and adding ascending `_lock_wallets_in_order` (`service.py`).
  6. Replacing `threading.get_ident()` worker tracking (`1313819`) with separate per-worker scheduler closures and eliminating 87 SQLite `date`/`datetime` adapter warnings cleanly (`test_payment_postgres_integration.py`, `test_payment_service.py`, `test_payment_repository.py`).
  7. Adding `"biller_code"` to `_build_event` for `workers/reconciliation_worker.py` compatibility and moving hardcoded fraud/velocity limits into `load_fraud_config()` environment settings (`fraud.py`, `service.py`).
- **Key lesson:** Concurrency, transaction boundaries, and cross-runtime CI behavior (`threading.get_ident()` reuse, SQLite vs PostgreSQL `FOR UPDATE`/`DATE`/`NUMERIC`) cannot be trusted from AI drafts alone; explicit code reviews and real Docker PostgreSQL concurrency tests caught every subtle issue before final merge.
