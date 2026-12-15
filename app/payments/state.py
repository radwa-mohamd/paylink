"""State pattern for the PayLink payment lifecycle.

Each lifecycle state is represented by a dedicated ``PaymentStateBehavior``
subclass that defines only the transitions permitted from that state.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from app.payments.models import PaymentState


class InvalidStateTransition(Exception):
    """Raised when an event is not permitted in the current payment state."""

    def __init__(self, current_state: PaymentState, action: str) -> None:
        self.current_state = current_state
        self.action = action
        super().__init__(
            f"Cannot perform '{action}' while payment is in state '{current_state.value}'"
        )


class PaymentStateBehavior(ABC):
    """Base state class: rejects every transition unless overridden."""

    is_terminal: bool = False

    @property
    @abstractmethod
    def state(self) -> PaymentState:
        """Lifecycle state represented by this behavior class."""

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"

    def hold_funds(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        raise InvalidStateTransition(self.state, "hold_funds")

    def reject(
        self, machine: PaymentStateMachine, reason: str | None = None
    ) -> PaymentStateBehavior:
        raise InvalidStateTransition(self.state, "reject")

    def mark_sent(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        raise InvalidStateTransition(self.state, "mark_sent")

    def confirm(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        raise InvalidStateTransition(self.state, "confirm")

    def fail(
        self, machine: PaymentStateMachine, reason: str | None = None
    ) -> PaymentStateBehavior:
        raise InvalidStateTransition(self.state, "fail")

    def mark_unknown(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        raise InvalidStateTransition(self.state, "mark_unknown")

    def refund(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        raise InvalidStateTransition(self.state, "refund")


class InitiatedState(PaymentStateBehavior):
    @property
    def state(self) -> PaymentState:
        return PaymentState.INITIATED

    def hold_funds(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        return FundsHeldState()

    def reject(
        self, machine: PaymentStateMachine, reason: str | None = None
    ) -> PaymentStateBehavior:
        machine.reason = reason
        return RejectedState()


class FundsHeldState(PaymentStateBehavior):
    @property
    def state(self) -> PaymentState:
        return PaymentState.FUNDS_HELD

    def mark_sent(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        return SentToBillerState()


class SentToBillerState(PaymentStateBehavior):
    @property
    def state(self) -> PaymentState:
        return PaymentState.SENT_TO_BILLER

    def confirm(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        return CompletedState()

    def fail(
        self, machine: PaymentStateMachine, reason: str | None = None
    ) -> PaymentStateBehavior:
        machine.reason = reason
        return FailedState()

    def mark_unknown(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        return UnknownState()


class UnknownState(PaymentStateBehavior):
    """Awaiting callback, retry, or settlement file; never refunded directly."""

    @property
    def state(self) -> PaymentState:
        return PaymentState.UNKNOWN

    def confirm(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        return CompletedState()

    def fail(
        self, machine: PaymentStateMachine, reason: str | None = None
    ) -> PaymentStateBehavior:
        machine.reason = reason
        return FailedState()


class FailedState(PaymentStateBehavior):
    @property
    def state(self) -> PaymentState:
        return PaymentState.FAILED

    def refund(self, machine: PaymentStateMachine) -> PaymentStateBehavior:
        return RefundedState()


class CompletedState(PaymentStateBehavior):
    is_terminal = True

    @property
    def state(self) -> PaymentState:
        return PaymentState.COMPLETED


class RejectedState(PaymentStateBehavior):
    is_terminal = True

    @property
    def state(self) -> PaymentState:
        return PaymentState.REJECTED


class RefundedState(PaymentStateBehavior):
    is_terminal = True

    @property
    def state(self) -> PaymentState:
        return PaymentState.REFUNDED


_STATE_FACTORIES: dict[PaymentState, type[PaymentStateBehavior]] = {
    PaymentState.INITIATED: InitiatedState,
    PaymentState.FUNDS_HELD: FundsHeldState,
    PaymentState.SENT_TO_BILLER: SentToBillerState,
    PaymentState.COMPLETED: CompletedState,
    PaymentState.FAILED: FailedState,
    PaymentState.UNKNOWN: UnknownState,
    PaymentState.REJECTED: RejectedState,
    PaymentState.REFUNDED: RefundedState,
}


class PaymentStateMachine:
    """Context object that delegates lifecycle transitions to its current state."""

    def __init__(
        self,
        initial_state: PaymentStateBehavior | None = None,
        reason: str | None = None,
    ) -> None:
        self._state: PaymentStateBehavior = (
            initial_state if initial_state is not None else InitiatedState()
        )
        self.reason = reason

    @classmethod
    def from_state(
        cls, state: PaymentState | str, reason: str | None = None
    ) -> PaymentStateMachine:
        resolved = state if isinstance(state, PaymentState) else PaymentState(state)
        return cls(initial_state=_STATE_FACTORIES[resolved](), reason=reason)

    @property
    def current_state(self) -> PaymentStateBehavior:
        return self._state

    @property
    def state(self) -> PaymentState:
        return self._state.state

    @property
    def is_terminal(self) -> bool:
        return self._state.is_terminal

    def hold_funds(self) -> PaymentState:
        self._state = self._state.hold_funds(self)
        return self.state

    def reject(self, reason: str | None = None) -> PaymentState:
        self._state = self._state.reject(self, reason=reason)
        return self.state

    def mark_sent(self) -> PaymentState:
        self._state = self._state.mark_sent(self)
        return self.state

    def confirm(self) -> PaymentState:
        self._state = self._state.confirm(self)
        return self.state

    def fail(self, reason: str | None = None) -> PaymentState:
        self._state = self._state.fail(self, reason=reason)
        return self.state

    def mark_unknown(self) -> PaymentState:
        self._state = self._state.mark_unknown(self)
        return self.state

    def refund(self) -> PaymentState:
        self._state = self._state.refund(self)
        return self.state
