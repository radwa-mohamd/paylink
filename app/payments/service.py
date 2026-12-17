"""Payment orchestration service and Role 3 port adapters.

Transaction ownership belongs to the caller/API layer: neither PaymentService
nor repository functions call db.commit() or db.rollback() on the caller's
outer transaction. External biller HTTP calls run between two caller-committed
phases so database locks are never held across network I/O.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
import sqlalchemy as sa
from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session

from app.billers.base import BillerResult, InquiryNotSupported, Outcome
from app.billers.factory import UnknownBiller
from app.billers.retry import schedule_retries
from app.catalog.repository import get_service, quote_fee
from app.fees.commission import calculate_commission
from app.messaging.publisher import publish_payment_event
from app.payments import repository
from app.payments.fraud import (
    FraudCheckRequest,
    FraudHandler,
    build_default_fraud_chain,
    load_fraud_config,
)
from app.payments.models import Payment, PaymentState, PaymentStateHistory
from app.payments.repository import CAIRO_TZ
from app.payments.state import InvalidStateTransition, PaymentStateMachine
from app.reconciliation.models import PaymentRecord
from app.wallet.ledger import InsufficientFunds
from app.wallet.repository import charge_funds, credit_commission, hold_funds, release_funds

logger = logging.getLogger(__name__)

DEFAULT_STALE_PAYMENT_SECONDS = int(os.environ.get("STALE_PAYMENT_SECONDS", "60"))
MAX_ACCOUNT_REF_LENGTH = 100

_WALLETS_TABLE = sa.table("wallets", sa.column("wallet_id"))

_PENDING_EVENTS_KEY = "_paylink_pending_payment_events"
_HOOK_INSTALLED_KEY = "_paylink_payment_event_hook_installed"

RECONCILIATION_STATES = (
    PaymentState.SENT_TO_BILLER,
    PaymentState.UNKNOWN,
    PaymentState.COMPLETED,
    PaymentState.FAILED,
    PaymentState.REFUNDED,
)


class PaymentError(Exception):
    """Base error for Payment Processing domain failures."""


class CustomerNotFoundError(PaymentError):
    """Raised when the customer or customer wallet does not exist."""


class AgentNotFoundError(PaymentError):
    """Raised when the specified agent does not exist or has no wallet."""


class ServiceUnavailableError(PaymentError):
    """Raised when a biller service is missing, inactive, or lacks fee rules."""


class InvalidPaymentAmountError(PaymentError):
    """Raised when bill_amount violates service-specific limits or is invalid."""


class InquiryUnsupportedError(PaymentError):
    """Raised when the selected biller does not support live bill inquiry."""


class IdempotencyConflictError(PaymentError):
    """Raised when an idempotency key is reused with different payment parameters."""


class PaymentNotFoundError(PaymentError):
    """Raised when a payment reference cannot be found."""


@dataclass(frozen=True)
class BillInquiryQuote:
    service_id: int
    biller_id: int
    biller_name: str
    account_ref: str
    bill_amount: Decimal
    fee_amount: Decimal
    total_amount: Decimal
    currency: str = "EGP"


@dataclass(frozen=True)
class PaymentResult:
    payment_id: int
    reference: str
    state: PaymentState
    bill_amount: Decimal
    fee_amount: Decimal
    total_amount: Decimal
    biller_reference: str | None = None
    reason: str | None = None
    replayed: bool = False


@dataclass(frozen=True)
class PreparedPayment:
    result: PaymentResult
    needs_biller_call: bool
    biller_code: str | None = None
    event: dict | None = None


def _default_reference() -> str:
    return f"PL-{uuid.uuid4().hex[:12].upper()}"


def _validate_bill_amount(bill_amount: Decimal) -> Decimal:
    if not isinstance(bill_amount, Decimal) or not bill_amount.is_finite():
        raise InvalidPaymentAmountError("bill_amount must be a finite Decimal")
    if bill_amount != bill_amount.quantize(Decimal("0.01")):
        raise InvalidPaymentAmountError("bill_amount must have at most 2 decimal places")
    return bill_amount


def _validate_account_ref(account_ref: str) -> str:
    if not isinstance(account_ref, str):
        raise TypeError("account_ref must be a string")
    normalized = account_ref.strip()
    if not normalized:
        raise ValueError("account_ref must be a non-empty string")
    if len(normalized) > MAX_ACCOUNT_REF_LENGTH:
        raise ValueError(f"account_ref must be at most {MAX_ACCOUNT_REF_LENGTH} characters")
    return normalized


def _lock_wallets_in_order(db: Session, wallet_ids: Iterable[int]) -> None:
    """Lock wallet rows in deterministic ascending wallet_id order to avoid AB-BA deadlocks."""
    for wallet_id in sorted(set(wallet_ids)):
        stmt = (
            sa.select(_WALLETS_TABLE.c.wallet_id)
            .where(_WALLETS_TABLE.c.wallet_id == wallet_id)
            .with_for_update()
        )
        if db.execute(stmt).first() is None:
            raise LookupError(f"Wallet {wallet_id} not found")


def _to_payment_result(payment: Payment, *, replayed: bool = False) -> PaymentResult:
    return PaymentResult(
        payment_id=payment.payment_id,
        reference=payment.reference,
        state=PaymentState(payment.state),
        bill_amount=payment.bill_amount,
        fee_amount=payment.fee_amount,
        total_amount=payment.total_amount,
        biller_reference=payment.biller_reference,
        reason=payment.reason,
        replayed=replayed,
    )


def _ensure_matching_payload(
    existing: Payment,
    *,
    service_id: int,
    account_ref: str,
    bill_amount: Decimal,
    agent_id: int | None,
) -> None:
    if (
        existing.service_id != service_id
        or existing.account_ref != account_ref
        or existing.bill_amount != bill_amount
        or existing.agent_id != agent_id
    ):
        raise IdempotencyConflictError(
            "Idempotency-Key was already used with different payment parameters"
        )


def _build_event(
    payment: Payment,
    *,
    event_type: str,
    biller_name: str,
    phone: str,
    device_token: str = "",
    reason: str | None = None,
) -> dict:
    event = {
        "event_id": f"{payment.reference}:{event_type}:{payment.state}",
        "event_type": event_type,
        "payment_id": payment.payment_id,
        "customer_id": payment.customer_id,
        "amount": str(payment.bill_amount),
        "fee": str(payment.fee_amount),
        "biller": biller_name,
        "biller_code": biller_name.strip().lower(),
        "reference": payment.reference,
        "phone": phone,
        "device_token": device_token,
    }
    if reason is not None:
        event["reason"] = reason
    return event


def _queue_after_commit(db: Session, service: PaymentService, event: dict) -> None:
    pending = db.info.setdefault(_PENDING_EVENTS_KEY, [])
    pending.append((service, event))
    if db.info.get(_HOOK_INSTALLED_KEY):
        return

    @sa_event.listens_for(db, "after_commit")
    def _flush_pending_events(session: Session) -> None:
        items = session.info.pop(_PENDING_EVENTS_KEY, [])
        for svc, evt in items:
            svc.publish_event_safely(evt)

    @sa_event.listens_for(db, "after_rollback")
    def _discard_pending_events(session: Session) -> None:
        session.info.pop(_PENDING_EVENTS_KEY, None)

    db.info[_HOOK_INSTALLED_KEY] = True


class PaymentService:
    """Orchestrates bill inquiry, payment preparation, biller settlement, and recovery."""

    def __init__(
        self,
        *,
        biller_factory: Any,
        event_publisher: Callable[[dict], None] = publish_payment_event,
        retry_scheduler: Callable[[Session, int, str, str, datetime], None] = schedule_retries,
        fraud_chain_builder: Callable[..., FraudHandler] = build_default_fraud_chain,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        reference_generator: Callable[[], str] | None = None,
        stale_payment_seconds: int = DEFAULT_STALE_PAYMENT_SECONDS,
    ) -> None:
        if isinstance(stale_payment_seconds, bool) or not isinstance(stale_payment_seconds, int):
            raise TypeError("stale_payment_seconds must be an integer")
        if stale_payment_seconds <= 0:
            raise ValueError("stale_payment_seconds must be positive")
        self._biller_factory = biller_factory
        self._event_publisher = event_publisher
        self._retry_scheduler = retry_scheduler
        self._fraud_chain_builder = fraud_chain_builder
        self._clock = clock
        self._reference_generator = reference_generator or _default_reference
        self.stale_payment_seconds = stale_payment_seconds

    def _now_utc(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return now.astimezone(UTC)

    def inquire_bill(
        self, db: Session, *, service_id: int, account_ref: str
    ) -> BillInquiryQuote:
        account_ref = _validate_account_ref(account_ref)
        service = get_service(db, service_id)
        if service is None or not service.is_active:
            raise ServiceUnavailableError(f"Service {service_id} not found or inactive")

        try:
            adapter = self._biller_factory.for_biller(service.biller_name.lower())
        except UnknownBiller as exc:
            raise ServiceUnavailableError(str(exc)) from exc

        try:
            inquiry = adapter.inquire(account_ref)
        except InquiryNotSupported as exc:
            raise InquiryUnsupportedError(str(exc)) from exc
        except (
            httpx.HTTPError,
            ET.ParseError,
            json.JSONDecodeError,
            InvalidOperation,
            KeyError,
            TypeError,
        ) as exc:
            raise ServiceUnavailableError(
                f"Biller inquiry failed or returned malformed data: {exc}"
            ) from exc

        _validate_bill_amount(inquiry.amount_due)
        if inquiry.amount_due < service.min_amount or inquiry.amount_due > service.max_amount:
            raise InvalidPaymentAmountError(
                f"Amount must be between {service.min_amount} and {service.max_amount}"
            )

        cairo_date = self._now_utc().astimezone(CAIRO_TZ).date()
        try:
            fee = quote_fee(db, service_id, inquiry.amount_due, cairo_date)
        except LookupError as exc:
            raise ServiceUnavailableError(str(exc)) from exc

        return BillInquiryQuote(
            service_id=service.service_id,
            biller_id=service.biller_id,
            biller_name=service.biller_name,
            account_ref=account_ref,
            bill_amount=inquiry.amount_due,
            fee_amount=fee,
            total_amount=inquiry.amount_due + fee,
            currency=inquiry.currency,
        )

    def prepare_payment(
        self,
        db: Session,
        *,
        customer_id: int,
        service_id: int,
        account_ref: str,
        bill_amount: Decimal,
        idempotency_key: str,
        agent_id: int | None = None,
        device_token: str = "",
    ) -> PreparedPayment:
        """Phase 1: validate, run fraud checks, hold funds, and mark SentToBiller.

        Does not commit; caller must commit before invoking `call_biller`.
        """
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ValueError("idempotency_key must be a non-empty string")
        account_ref = _validate_account_ref(account_ref)
        _validate_bill_amount(bill_amount)

        contact = repository.get_customer_wallet_contact(db, customer_id, for_update=True)
        if contact is None:
            raise CustomerNotFoundError(f"Customer {customer_id} not found")

        existing = repository.get_payment_by_idempotency_key(db, customer_id, idempotency_key)
        if existing is not None:
            _ensure_matching_payload(
                existing,
                service_id=service_id,
                account_ref=account_ref,
                bill_amount=bill_amount,
                agent_id=agent_id,
            )
            return PreparedPayment(
                result=_to_payment_result(existing, replayed=True),
                needs_biller_call=False,
                event=None,
            )

        service = get_service(db, service_id)
        if service is None or not service.is_active:
            raise ServiceUnavailableError(f"Service {service_id} not found or inactive")

        if bill_amount < service.min_amount or bill_amount > service.max_amount:
            raise InvalidPaymentAmountError(
                f"Amount must be between {service.min_amount} and {service.max_amount}"
            )

        try:
            self._biller_factory.for_biller(service.biller_name.lower())
        except UnknownBiller as exc:
            raise ServiceUnavailableError(
                f"Biller {service.biller_name} is not configured"
            ) from exc

        if agent_id is not None and repository.get_agent_wallet_id(db, agent_id) is None:
            raise AgentNotFoundError(f"Agent {agent_id} not found")

        now = self._now_utc()
        cairo_date = now.astimezone(CAIRO_TZ).date()
        try:
            fee_amount = quote_fee(db, service_id, bill_amount, cairo_date)
        except LookupError as exc:
            raise ServiceUnavailableError(str(exc)) from exc
        total_amount = bill_amount + fee_amount

        payment, created = repository.reserve_or_get_payment(
            db,
            reference=self._reference_generator(),
            idempotency_key=idempotency_key,
            customer_id=customer_id,
            wallet_id=contact.wallet_id,
            biller_id=service.biller_id,
            service_id=service_id,
            agent_id=agent_id,
            account_ref=account_ref,
            bill_amount=bill_amount,
            fee_amount=fee_amount,
            total_amount=total_amount,
            state=PaymentState.INITIATED,
            created_at=now,
        )
        if not created:
            _ensure_matching_payload(
                payment,
                service_id=service_id,
                account_ref=account_ref,
                bill_amount=bill_amount,
                agent_id=agent_id,
            )
            return PreparedPayment(
                result=_to_payment_result(payment, replayed=True),
                needs_biller_call=False,
                event=None,
            )

        fraud_config = load_fraud_config()
        profile = repository.get_customer_fraud_profile(db, customer_id, for_update=False)
        daily_used = repository.get_daily_used(db, customer_id, cairo_date)
        recent_attempts = repository.get_recent_attempt_timestamps(
            db,
            customer_id,
            now - timedelta(seconds=fraud_config.window_seconds),
            include_rejected=True,
            exclude_payment_id=payment.payment_id,
        )
        fraud_result = self._fraud_chain_builder().handle(
            FraudCheckRequest(
                amount=bill_amount,
                verification_level=profile.verification_level,
                account_status=profile.status,
                blocked_until=profile.blocked_until,
                daily_used=daily_used,
                recent_attempt_timestamps=recent_attempts,
                now=now,
            )
        )
        if not fraud_result.allowed:
            repository.record_state_transition(
                db,
                payment,
                to_state=PaymentState.REJECTED,
                reason=fraud_result.reason,
                changed_at=now,
            )
            if (
                fraud_result.code == "VELOCITY_LIMIT_EXCEEDED"
                and fraud_result.block_until is not None
            ):
                repository.set_temporary_block(
                    db, customer_id, fraud_result.block_until, updated_at=now
                )
                repository.add_audit_log(
                    db,
                    actor_id=customer_id,
                    actor_role="SYSTEM",
                    action="VELOCITY_BLOCK",
                    target_type="CUSTOMER",
                    target_id=customer_id,
                    new_value=fraud_result.block_until.isoformat(),
                    reason=fraud_result.reason,
                    created_at=now,
                )
            event = _build_event(
                payment,
                event_type="payment.failed",
                biller_name=service.biller_name,
                phone=contact.phone,
                device_token=device_token,
                reason=fraud_result.reason,
            )
            return PreparedPayment(
                result=_to_payment_result(payment),
                needs_biller_call=False,
                event=event,
            )

        try:
            hold_funds(
                db,
                contact.wallet_id,
                total_amount,
                reference_type="PAYMENT",
                reference_id=payment.payment_id,
            )
        except InsufficientFunds:
            reason = "Insufficient wallet balance"
            repository.record_state_transition(
                db,
                payment,
                to_state=PaymentState.REJECTED,
                reason=reason,
                changed_at=now,
            )
            event = _build_event(
                payment,
                event_type="payment.failed",
                biller_name=service.biller_name,
                phone=contact.phone,
                device_token=device_token,
                reason=reason,
            )
            return PreparedPayment(
                result=_to_payment_result(payment),
                needs_biller_call=False,
                event=event,
            )

        repository.record_state_transition(
            db, payment, to_state=PaymentState.FUNDS_HELD, changed_at=now
        )
        repository.record_state_transition(
            db, payment, to_state=PaymentState.SENT_TO_BILLER, changed_at=now
        )
        return PreparedPayment(
            result=_to_payment_result(payment),
            needs_biller_call=True,
            biller_code=service.biller_name.lower(),
            event=None,
        )

    def call_biller(
        self, *, biller_code: str, reference: str, bill_amount: Decimal
    ) -> BillerResult:
        """Phase 2: execute the external biller HTTP call without any DB locks."""
        try:
            adapter = self._biller_factory.for_biller(biller_code)
            return adapter.pay(reference, bill_amount)
        except Exception:
            logger.exception("Biller call failed unexpectedly for reference %s", reference)
            return BillerResult(Outcome.NO_ANSWER)

    def settle_payment(
        self,
        db: Session,
        reference: str,
        result: BillerResult,
        *,
        device_token: str = "",
    ) -> tuple[PaymentResult, dict | None]:
        """Phase 3: persist biller outcome in caller's transaction (no commit)."""
        return self.apply_biller_outcome(db, reference, result, device_token=device_token)

    def apply_biller_outcome(
        self,
        db: Session,
        reference: str,
        result: BillerResult,
        *,
        device_token: str = "",
    ) -> tuple[PaymentResult, dict | None]:
        """Apply CONFIRMED, REFUSED, NO_ANSWER, or ACCEPTED without committing."""
        payment = repository.get_payment_by_reference(db, reference, for_update=True)
        if payment is None:
            raise PaymentNotFoundError(f"Payment {reference} not found")

        machine = PaymentStateMachine.from_state(payment.state, reason=payment.reason)
        if machine.is_terminal:
            return _to_payment_result(payment), None

        if result.outcome == Outcome.ACCEPTED:
            if machine.state not in (PaymentState.SENT_TO_BILLER, PaymentState.UNKNOWN):
                raise InvalidStateTransition(machine.state, "accept")
            return _to_payment_result(payment), None

        # Validate the target state transition before performing any wallet mutations.
        if result.outcome == Outcome.CONFIRMED:
            machine.confirm()
        elif result.outcome == Outcome.REFUSED:
            reason = result.reason_code or "Payment refused by biller"
            machine.fail(reason=reason)
            machine.refund()
        elif payment.state != PaymentState.UNKNOWN.value:
            machine.mark_unknown()

        biller_name = repository.get_biller_name(db, payment.biller_id) or "your biller"
        contact = repository.get_customer_wallet_contact(db, payment.customer_id)
        phone = contact.phone if contact is not None else ""
        now = self._now_utc()

        if result.outcome == Outcome.CONFIRMED:
            commission = Decimal("0.00")
            agent_wallet_id: int | None = None
            if payment.agent_id is not None:
                commission = calculate_commission(payment.fee_amount)
                if commission > 0:
                    agent_wallet_id = repository.get_agent_wallet_id(db, payment.agent_id)
            if agent_wallet_id is not None:
                _lock_wallets_in_order(db, (payment.wallet_id, agent_wallet_id))
            charge_funds(
                db,
                payment.wallet_id,
                payment.total_amount,
                "PAYMENT",
                payment.payment_id,
            )
            if agent_wallet_id is not None:
                credit_commission(
                    db, agent_wallet_id, commission, "PAYMENT", payment.payment_id
                )
            repository.add_audit_log(
                db,
                actor_id=payment.customer_id,
                actor_role="SYSTEM",
                action="PAYMENT_CHARGE",
                target_type="PAYMENT",
                target_id=payment.payment_id,
                old_value=payment.state,
                new_value=PaymentState.COMPLETED.value,
                reason=result.biller_reference,
                created_at=now,
            )
            repository.record_state_transition(
                db,
                payment,
                to_state=PaymentState.COMPLETED,
                biller_reference=result.biller_reference,
                changed_at=now,
            )
            event = _build_event(
                payment,
                event_type="payment.completed",
                biller_name=biller_name,
                phone=phone,
                device_token=device_token,
            )
            return _to_payment_result(payment), event

        if result.outcome == Outcome.REFUSED:
            reason = result.reason_code or "Payment refused by biller"
            repository.record_state_transition(
                db,
                payment,
                to_state=PaymentState.FAILED,
                reason=reason,
                changed_at=now,
            )
            release_funds(
                db,
                payment.wallet_id,
                payment.total_amount,
                "PAYMENT",
                payment.payment_id,
            )
            repository.add_audit_log(
                db,
                actor_id=payment.customer_id,
                actor_role="SYSTEM",
                action="PAYMENT_RELEASE",
                target_type="PAYMENT",
                target_id=payment.payment_id,
                old_value=PaymentState.FAILED.value,
                new_value=PaymentState.REFUNDED.value,
                reason=reason,
                created_at=now,
            )
            repository.record_state_transition(
                db,
                payment,
                to_state=PaymentState.REFUNDED,
                reason=reason,
                changed_at=now,
            )
            # Uses payment.failed so the refusal reason is delivered with Role 4's existing
            # templates; switching to payment.refunded with wallet-release wording + reason
            # needs later coordination with Role 4.
            event = _build_event(
                payment,
                event_type="payment.failed",
                biller_name=biller_name,
                phone=phone,
                device_token=device_token,
                reason=reason,
            )
            return _to_payment_result(payment), event

        # Outcome.NO_ANSWER: only SentToBiller -> Unknown schedules retries once.
        if payment.state == PaymentState.SENT_TO_BILLER.value:
            repository.record_state_transition(
                db, payment, to_state=PaymentState.UNKNOWN, changed_at=now
            )
            if not repository.has_retry_attempts(db, payment.payment_id):
                self._retry_scheduler(
                    db, payment.payment_id, payment.reference, biller_name.lower(), now
                )
            event = _build_event(
                payment,
                event_type="payment.unknown",
                biller_name=biller_name,
                phone=phone,
                device_token=device_token,
            )
            return _to_payment_result(payment), event

        return _to_payment_result(payment), None

    def publish_event_safely(self, event: dict | None) -> None:
        """Publish a notification event post-commit; never raise on broker failure."""
        if event is None:
            return
        try:
            self._event_publisher(event)
        except Exception:
            logger.warning(
                "Failed to publish %s for payment %s",
                event.get("event_type"),
                event.get("reference"),
                exc_info=True,
            )

    def recover_stale_sent_payments(
        self, db: Session, *, stale_before: datetime | None = None
    ) -> tuple[list[PaymentResult], list[dict]]:
        """Move stale SentToBiller rows to Unknown and schedule query_status retries."""
        now = self._now_utc()
        cutoff = (
            stale_before
            if stale_before is not None
            else now - timedelta(seconds=self.stale_payment_seconds)
        )
        stale_payments = repository.list_stale_sent_payments(db, cutoff, skip_locked=True)
        results: list[PaymentResult] = []
        events: list[dict] = []
        for payment in stale_payments:
            result, event = self.apply_biller_outcome(
                db, payment.reference, BillerResult(Outcome.NO_ANSWER)
            )
            results.append(result)
            if event is not None:
                events.append(event)
        return results, events

    def get_payment_details(
        self, db: Session, reference: str
    ) -> tuple[Payment, list[PaymentStateHistory]]:
        payment = repository.get_payment_by_reference(db, reference)
        if payment is None:
            raise PaymentNotFoundError(f"Payment {reference} not found")
        return payment, repository.get_payment_history(db, payment.payment_id)

    def block_customer(
        self,
        db: Session,
        *,
        customer_id: int,
        actor_id: int | None,
        actor_role: str,
        reason: str,
    ) -> None:
        profile = repository.get_customer_fraud_profile(db, customer_id, for_update=True)
        if profile is None:
            raise CustomerNotFoundError(f"Customer {customer_id} not found")
        repository.set_customer_status(db, customer_id, "BLOCKED")
        repository.add_audit_log(
            db,
            actor_id=actor_id,
            actor_role=actor_role,
            action="ACCOUNT_BLOCK",
            target_type="CUSTOMER",
            target_id=customer_id,
            old_value=profile.status,
            new_value="BLOCKED",
            reason=reason,
            created_at=self._now_utc(),
        )

    def unblock_customer(
        self,
        db: Session,
        *,
        customer_id: int,
        actor_id: int | None,
        actor_role: str,
        reason: str,
    ) -> None:
        profile = repository.get_customer_fraud_profile(db, customer_id, for_update=True)
        if profile is None:
            raise CustomerNotFoundError(f"Customer {customer_id} not found")
        now = self._now_utc()
        repository.set_customer_status(db, customer_id, "ACTIVE")
        repository.clear_temporary_block(db, customer_id, updated_at=now)
        repository.add_audit_log(
            db,
            actor_id=actor_id,
            actor_role=actor_role,
            action="ACCOUNT_UNBLOCK",
            target_type="CUSTOMER",
            target_id=customer_id,
            old_value=profile.status,
            new_value="ACTIVE",
            reason=reason,
            created_at=now,
        )


class PaymentOutcomePortAdapter:
    """Implements Role 3's PaymentOutcomePort using caller-owned transactions."""

    def __init__(self, db: Session, service: PaymentService) -> None:
        self._db = db
        self._service = service

    def report_outcome(self, reference: str, result: BillerResult) -> None:
        _, event = self._service.apply_biller_outcome(self._db, reference, result)
        if event is not None:
            _queue_after_commit(self._db, self._service, event)


class PaymentQueryPortAdapter:
    """Implements Role 3's PaymentQueryPort for nightly reconciliation."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def payments_for(self, biller_id: int, day: date) -> list[PaymentRecord]:
        payments = repository.list_payments_for_biller_day(
            self._db, biller_id, day, states=RECONCILIATION_STATES
        )
        return [
            PaymentRecord(
                payment_id=p.payment_id,
                reference=p.reference,
                amount=p.bill_amount,
                state=p.state,
            )
            for p in payments
        ]
