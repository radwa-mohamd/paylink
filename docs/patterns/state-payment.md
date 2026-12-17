# Pattern note: State (payment lifecycle)

Owner: Habiba (Role 2 — Payment Processing & Fraud Checks).  
Code: `app/payments/state.py`, `app/payments/models.py`. Tests: `tests/test_payment_state.py`.

## 1. Design Problem

Every PayLink payment moves through eight strictly defined lifecycle states from Section 2.5 of the brief and `docs/design/payment-state.mmd`:

`Initiated`, `FundsHeld`, `SentToBiller`, `Completed`, `Failed`, `Unknown`, `Rejected`, and `Refunded`.

Each state permits only specific events (`hold_funds`, `reject`, `mark_sent`, `confirm`, `fail`, `mark_unknown`, `refund`). Critically:
- `Completed`, `Rejected`, and `Refunded` are terminal states that cannot transition further.
- `Unknown` must **never** transition directly to `Refunded`; held funds stay reserved until confirmation or refusal moves the payment to `Completed` or `Failed` (and only `Failed` transitions to `Refunded` when held funds are released).
- Fraud/insufficient-funds rejection happens only from `Initiated -> Rejected`, while biller refusal happens only from `SentToBiller` or `Unknown` (`-> Failed -> Refunded`).

Encoding all 8 states x 7 actions in conditional `if/elif` chains inside orchestration code scatters transition rules and makes illegal money transitions easy to miss.

## 2. Why the State Pattern Was Selected

The State Pattern encapsulates state-specific transition behavior inside dedicated classes (`PaymentStateBehavior` subclasses) while keeping a lightweight context (`PaymentStateMachine`) independent of SQLAlchemy models, FastAPI routers, and wallet operations. Adding or auditing transitions for a given state stays localized to that state's class rather than buried in branching logic.

## 3. Code Before and Why an Alternative Was Rejected

In Git history, no earlier procedural transition implementation was committed prior to `ca9008c` (`Implement payment state pattern and fraud checks`), where `app/payments/state.py` and `tests/test_payment_state.py` were introduced directly.

An illustrative example of the monolithic branching alternative that was intentionally avoided (never committed):

```python
def transition_payment(payment, action: str, reason: str | None = None) -> None:
    if payment.state == "Initiated" and action == "hold_funds":
        payment.state = "FundsHeld"
    elif payment.state in ("SentToBiller", "Unknown") and action == "confirm":
        payment.state = "Completed"
    elif payment.state == "Unknown" and action == "refund":
        raise ValueError("Cannot refund Unknown")  # easy to miss across 8 x 7 cases
```

As states and events grow (`8 states x 7 actions`), scattering conditional checks across callers risks missing guardrails such as preventing `Unknown -> Refunded` or leaving `.reason` intact when an illegal transition is rejected.

## 4. Implementation and Concrete State Classes

In `app/payments/state.py`:

- **Base class (`PaymentStateBehavior(ABC)`):** Defines `is_terminal: bool = False`, abstract `@property def state(self) -> PaymentState`, and default transition methods (`hold_funds`, `reject`, `mark_sent`, `confirm`, `fail`, `mark_unknown`, `refund`) that all raise `InvalidStateTransition(self.state, action)`.
- **Concrete state classes:**
  - `InitiatedState`: allows `hold_funds -> FundsHeldState`, `reject(reason) -> RejectedState`.
  - `FundsHeldState`: allows `mark_sent -> SentToBillerState`.
  - `SentToBillerState`: allows `confirm -> CompletedState`, `fail(reason) -> FailedState`, `mark_unknown -> UnknownState`.
  - `UnknownState`: allows `confirm -> CompletedState`, `fail(reason) -> FailedState` (rejects `refund` directly).
  - `FailedState`: allows `refund -> RefundedState`.
  - Terminal classes `CompletedState`, `RejectedState`, `RefundedState`: set `is_terminal = True` and inherit rejection of every transition.
- **Context (`PaymentStateMachine`):**
  - Holds current `PaymentStateBehavior` and `reason`, delegating each lifecycle method to `self._state`.
  - `PaymentStateMachine.from_state(state, reason=None)` rehydrates any persisted `PaymentState` or string via `_STATE_FACTORIES` (raising `ValueError` for unknown state strings).

## 5. How Transitions Are Validated

1. Orchestration callers (`PaymentService.apply_biller_outcome` in `app/payments/service.py`) and repository persistence (`repository.record_state_transition` in `app/payments/repository.py`) rehydrate `PaymentStateMachine.from_state(payment.state, reason=payment.reason)` **before** executing wallet mutations (`charge_funds`, `release_funds`, `credit_commission`) or writing `payment_state_history`.
2. Any forbidden event (such as `refund()` from `Unknown` or `Completed`, or `confirm()` from `Initiated` or `Failed`) raises `InvalidStateTransition(current_state, action)` without mutating `payment.state`, `payment.reason`, or wallet balances.

## 6. Relevant Tests (`tests/test_payment_state.py`)

- `test_state_behavior_is_abstract_and_machine_swaps_state_objects`
- `test_new_payment_starts_in_initiated_state`
- `test_happy_path_completes_payment`
- `test_initiated_rejection_path_for_fraud_or_insufficient_funds`
- `test_biller_refusal_moves_sent_to_failed_then_refunded`
- `test_timeout_moves_sent_to_unknown_and_later_confirms`
- `test_unknown_later_refused_moves_to_failed_then_refunded`
- `test_async_biller_stays_sent_to_biller_until_callback_confirms_or_refuses`
- `test_from_state_rehydrates_string_and_rejects_invalid_state`
- `test_unknown_cannot_be_refunded_directly`
- `test_completed_cannot_transition_to_refunded`
- `test_existing_reason_remains_unchanged_on_invalid_transition`
- `test_only_specified_transitions_and_terminal_flags_apply_per_state` (exhaustive matrix over all 8 states x 7 actions)

Service-level pre-wallet enforcement is also verified in `tests/test_payment_service.py`:
- `test_apply_biller_outcome_rejects_invalid_transition_before_wallet_mutation`
- `test_apply_biller_outcome_validates_accepted_state`

## 7. Advantages and Trade-Offs

- **Advantages:** Enforces brief Section 2.5 invariants in one DB-free domain module; prevents illegal transitions from touching ledger entries; easy to verify exhaustively with a state x action matrix test.
- **Trade-Offs:** Adds 8 small classes vs a compact lookup table, and requires coordination between `PaymentStateMachine` (domain transitions) and `Outcome.ACCEPTED` handling in `PaymentService.apply_biller_outcome` (since `ACCEPTED` keeps `SentToBiller` / `Unknown` unchanged rather than transitioning to a new state).

## 8. AI Assistance, Final Code, and Critical Evaluation

Based on the Phase 2 implementation and code-review sessions recorded in `docs/prompt-log.md` (Entry 4; exact pre-commit chat text is summarized from session history):
- **Prompt (summary) & answer:** AI was asked to implement the Payment State Pattern in `app/payments/state.py` via TDD (`tests/test_payment_state.py` first) strictly matching `docs/design/payment-state.mmd` and `docs/part-2.md` without SQLAlchemy/FastAPI coupling. It generated 8 concrete `PaymentStateBehavior` subclasses, `PaymentStateMachine`, and initial transition tests.
- **Critique & fixes applied after review:**
  1. `PaymentStateBehavior` initially lacked an abstract method/property, meaning `PaymentStateBehavior()` could be instantiated directly instead of enforcing an abstract interface — fixed by adding abstract `@property def state(self) -> PaymentState`.
  2. `PaymentStateMachine.__init__` initially used `initial_state or InitiatedState()`, which relies on truthiness rather than explicit identity — fixed to `initial_state if initial_state is not None else InitiatedState()`.
  3. Added explicit behavioral tests confirming `from_state("Unknown")`, invalid state `ValueError`, `.current_state`/`.action` on `InvalidStateTransition`, unchanged `.reason` after rejected transitions, and `Completed` rejecting `refund()`.
- **Final code structure (`app/payments/state.py`):**

```python
class SentToBillerState(PaymentStateBehavior):
    @property
    def state(self) -> PaymentState:
        return PaymentState.SENT_TO_BILLER

    def confirm(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        return CompletedState()

    def fail(self, machine: PaymentStateMachine, reason: str | None = None) -> PaymentStateBehavior:
        machine.reason = reason
        return FailedState()

    def mark_unknown(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        return UnknownState()
```

Why this is better: transition rules live inside cohesive polymorphic state classes instead of fragile branching statements, `InvalidStateTransition` preserves `.current_state`/`.action`, and `PaymentStateMachine` is reusable cleanly in both `repository.py` and `service.py`.

## 9. Repository Mapping

| Pattern | Module / Folder | Tests |
| --- | --- | --- |
| State | `app/payments/` (`state.py`, `models.py`, `repository.py`, `service.py`) | `tests/test_payment_state.py`, `tests/test_payment_service.py` |

Detailed file breakdown:
- `PaymentState` enum: `app/payments/models.py`
- State classes & `PaymentStateMachine`: `app/payments/state.py`
- Transition guard on persistence: `app/payments/repository.py` (`record_state_transition`)
- Pre-wallet outcome validation: `app/payments/service.py` (`apply_biller_outcome`)
- Unit tests: `tests/test_payment_state.py`
