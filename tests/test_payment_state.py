import pytest

from app.payments.models import PaymentState
from app.payments.state import (
    CompletedState,
    FailedState,
    FundsHeldState,
    InitiatedState,
    InvalidStateTransition,
    PaymentStateBehavior,
    PaymentStateMachine,
    RefundedState,
    RejectedState,
    SentToBillerState,
    UnknownState,
)

ALL_ACTIONS = {
    "hold_funds": lambda m: m.hold_funds(),
    "reject": lambda m: m.reject("policy"),
    "mark_sent": lambda m: m.mark_sent(),
    "confirm": lambda m: m.confirm(),
    "fail": lambda m: m.fail("refused"),
    "mark_unknown": lambda m: m.mark_unknown(),
    "refund": lambda m: m.refund(),
}


def test_state_behavior_is_abstract_and_machine_swaps_state_objects():
    with pytest.raises(TypeError):
        PaymentStateBehavior()

    payment = PaymentStateMachine()
    assert isinstance(payment.current_state, InitiatedState)

    payment.hold_funds()
    assert isinstance(payment.current_state, FundsHeldState)

    payment.mark_sent()
    assert isinstance(payment.current_state, SentToBillerState)

    payment.mark_unknown()
    assert isinstance(payment.current_state, UnknownState)

    payment.fail("declined")
    assert isinstance(payment.current_state, FailedState)

    payment.refund()
    assert isinstance(payment.current_state, RefundedState)

    rejected = PaymentStateMachine()
    rejected.reject("blocked")
    assert isinstance(rejected.current_state, RejectedState)

    completed = PaymentStateMachine()
    completed.hold_funds()
    completed.mark_sent()
    completed.confirm()
    assert isinstance(completed.current_state, CompletedState)


def test_new_payment_starts_in_initiated_state():
    payment = PaymentStateMachine()

    assert payment.state == PaymentState.INITIATED
    assert payment.state.value == "Initiated"
    assert payment.is_terminal is False


def test_happy_path_completes_payment():
    payment = PaymentStateMachine()

    assert payment.hold_funds() == PaymentState.FUNDS_HELD
    assert payment.mark_sent() == PaymentState.SENT_TO_BILLER
    assert payment.confirm() == PaymentState.COMPLETED
    assert payment.is_terminal is True


def test_initiated_rejection_path_for_fraud_or_insufficient_funds():
    payment = PaymentStateMachine()

    assert payment.reject("daily limit exceeded") == PaymentState.REJECTED
    assert payment.reason == "daily limit exceeded"
    assert payment.is_terminal is True


def test_biller_refusal_moves_sent_to_failed_then_refunded():
    payment = PaymentStateMachine()
    payment.hold_funds()
    payment.mark_sent()

    assert payment.fail("AQ-102") == PaymentState.FAILED
    assert payment.reason == "AQ-102"
    assert payment.is_terminal is False

    assert payment.refund() == PaymentState.REFUNDED
    assert payment.is_terminal is True


def test_timeout_moves_sent_to_unknown_and_later_confirms():
    payment = PaymentStateMachine()
    payment.hold_funds()
    payment.mark_sent()

    assert payment.mark_unknown() == PaymentState.UNKNOWN
    assert payment.is_terminal is False

    assert payment.confirm() == PaymentState.COMPLETED
    assert payment.is_terminal is True


def test_unknown_later_refused_moves_to_failed_then_refunded():
    payment = PaymentStateMachine()
    payment.hold_funds()
    payment.mark_sent()
    payment.mark_unknown()

    assert payment.fail("NOT_IN_SETTLEMENT_FILE") == PaymentState.FAILED
    assert payment.reason == "NOT_IN_SETTLEMENT_FILE"
    assert payment.refund() == PaymentState.REFUNDED
    assert payment.is_terminal is True


def test_async_biller_stays_sent_to_biller_until_callback_confirms_or_refuses():
    confirmed_async = PaymentStateMachine()
    confirmed_async.hold_funds()
    confirmed_async.mark_sent()
    assert confirmed_async.state == PaymentState.SENT_TO_BILLER
    assert confirmed_async.confirm() == PaymentState.COMPLETED

    refused_async = PaymentStateMachine()
    refused_async.hold_funds()
    refused_async.mark_sent()
    assert refused_async.fail("TOPUPNET_FAILED") == PaymentState.FAILED
    assert refused_async.refund() == PaymentState.REFUNDED


def test_from_state_rehydrates_string_and_rejects_invalid_state():
    payment = PaymentStateMachine.from_state("Unknown")
    assert payment.state == PaymentState.UNKNOWN
    assert payment.confirm() == PaymentState.COMPLETED

    with pytest.raises(ValueError):
        PaymentStateMachine.from_state("NotAState")


def test_unknown_cannot_be_refunded_directly():
    payment = PaymentStateMachine.from_state(PaymentState.UNKNOWN)

    with pytest.raises(InvalidStateTransition) as exc_info:
        payment.refund()

    assert exc_info.value.current_state == PaymentState.UNKNOWN
    assert exc_info.value.action == "refund"
    assert payment.state == PaymentState.UNKNOWN


def test_completed_cannot_transition_to_refunded():
    payment = PaymentStateMachine.from_state(PaymentState.COMPLETED)

    with pytest.raises(InvalidStateTransition) as exc_info:
        payment.refund()

    assert exc_info.value.current_state == PaymentState.COMPLETED
    assert exc_info.value.action == "refund"
    assert payment.state == PaymentState.COMPLETED
    assert payment.is_terminal is True


def test_existing_reason_remains_unchanged_on_invalid_transition():
    payment = PaymentStateMachine.from_state(PaymentState.FAILED, reason="original refusal")

    for action in (
        lambda: payment.fail("overwrite refusal"),
        lambda: payment.reject("overwrite reject"),
    ):
        with pytest.raises(InvalidStateTransition):
            action()
        assert payment.state == PaymentState.FAILED
        assert payment.reason == "original refusal"


@pytest.mark.parametrize(
    ("initial_state", "allowed_actions", "expected_terminal"),
    [
        (PaymentState.INITIATED, {"hold_funds", "reject"}, False),
        (PaymentState.FUNDS_HELD, {"mark_sent"}, False),
        (PaymentState.SENT_TO_BILLER, {"confirm", "fail", "mark_unknown"}, False),
        (PaymentState.UNKNOWN, {"confirm", "fail"}, False),
        (PaymentState.FAILED, {"refund"}, False),
        (PaymentState.COMPLETED, set(), True),
        (PaymentState.REJECTED, set(), True),
        (PaymentState.REFUNDED, set(), True),
    ],
)
def test_only_specified_transitions_and_terminal_flags_apply_per_state(
    initial_state, allowed_actions, expected_terminal
):
    for action_name, invoke in ALL_ACTIONS.items():
        if action_name in allowed_actions:
            continue
        payment = PaymentStateMachine.from_state(initial_state)
        assert payment.is_terminal is expected_terminal

        with pytest.raises(InvalidStateTransition) as exc_info:
            invoke(payment)

        assert exc_info.value.current_state == initial_state
        assert exc_info.value.action == action_name
        assert payment.state == initial_state
