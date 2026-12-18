"""REST API of Payment Processing: bill inquiry, pay, payment history, block and unblock.

The router owns the transactions (see app/payments/service.py): a payment runs in three
steps, and the biller is called between two commits so that no database lock is held while
we wait for the network.

    1. prepare_payment  -> fraud checks, hold the money, SentToBiller   -> commit
    2. call_biller      -> HTTP call to the biller (timeout 10 seconds)
    3. settle_payment   -> Completed / Failed+Refunded / Unknown        -> commit -> event
"""
from datetime import datetime
from decimal import Decimal
from functools import lru_cache

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.billers.dependencies import get_biller_factory
from app.database import get_db
from app.payments.service import (
    AgentNotFoundError,
    CustomerNotFoundError,
    IdempotencyConflictError,
    InquiryUnsupportedError,
    InvalidPaymentAmountError,
    PaymentError,
    PaymentNotFoundError,
    PaymentResult,
    PaymentService,
    ServiceUnavailableError,
)
from app.payments.state import InvalidStateTransition

router = APIRouter(tags=["payment processing"])


@lru_cache
def get_payment_service() -> PaymentService:
    return PaymentService(biller_factory=get_biller_factory())


class InquiryRequest(BaseModel):
    service_id: int
    account_ref: str = Field(min_length=1, max_length=100, description="e.g. the meter number")


class InquiryResponse(BaseModel):
    service_id: int
    biller_name: str
    account_ref: str
    bill_amount: Decimal
    fee_amount: Decimal
    total_amount: Decimal
    currency: str


class PaymentRequest(BaseModel):
    customer_id: int
    service_id: int
    account_ref: str = Field(min_length=1, max_length=100)
    bill_amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    agent_id: int | None = Field(default=None, description="set when an agent pays for the customer")
    device_token: str = ""


class PaymentResponse(BaseModel):
    reference: str
    state: str
    bill_amount: Decimal
    fee_amount: Decimal
    total_amount: Decimal
    biller_reference: str | None = None
    reason: str | None = None
    replayed: bool = False


class HistoryItem(BaseModel):
    from_state: str | None
    to_state: str
    reason: str | None
    created_at: datetime | None


class PaymentDetailsResponse(PaymentResponse):
    customer_id: int
    service_id: int
    account_ref: str
    agent_id: int | None
    history: list[HistoryItem]


class AccountActionRequest(BaseModel):
    actor_id: int | None = Field(default=None, description="the support employee")
    reason: str = Field(min_length=1, max_length=200)


def _to_response(result: PaymentResult) -> PaymentResponse:
    return PaymentResponse(
        reference=result.reference,
        state=result.state.value,
        bill_amount=result.bill_amount,
        fee_amount=result.fee_amount,
        total_amount=result.total_amount,
        biller_reference=result.biller_reference,
        reason=result.reason,
        replayed=result.replayed,
    )


def _http_error(error: Exception) -> HTTPException:
    if isinstance(error, (CustomerNotFoundError, AgentNotFoundError, PaymentNotFoundError)):
        return HTTPException(404, str(error))
    if isinstance(error, IdempotencyConflictError):
        return HTTPException(409, str(error))
    if isinstance(error, ServiceUnavailableError):
        return HTTPException(503, str(error))
    if isinstance(error, (InquiryUnsupportedError, InvalidPaymentAmountError)):
        return HTTPException(422, str(error))
    if isinstance(error, (ValueError, TypeError)):
        return HTTPException(422, str(error))
    if isinstance(error, InvalidStateTransition):
        return HTTPException(409, str(error))
    return HTTPException(500, "Payment processing failed")


@router.post("/bills/inquiry", response_model=InquiryResponse)
def inquire_bill(
    body: InquiryRequest,
    db: Session = Depends(get_db),
    service: PaymentService = Depends(get_payment_service),
):
    """Ask the biller what the customer owes and show the fee and the total (FR-8)."""
    try:
        quote = service.inquire_bill(db, service_id=body.service_id, account_ref=body.account_ref)
    except (PaymentError, ValueError, TypeError) as error:
        raise _http_error(error) from error
    return InquiryResponse(
        service_id=quote.service_id,
        biller_name=quote.biller_name,
        account_ref=quote.account_ref,
        bill_amount=quote.bill_amount,
        fee_amount=quote.fee_amount,
        total_amount=quote.total_amount,
        currency=quote.currency,
    )


@router.post("/payments", response_model=PaymentResponse, status_code=201)
def pay_bill(
    body: PaymentRequest,
    response: Response,
    idempotency_key: str = Header(min_length=1, max_length=128),
    db: Session = Depends(get_db),
    service: PaymentService = Depends(get_payment_service),
):
    """Pay a bill from the wallet (FR-9).

    Send the same `Idempotency-Key` again and you get the first result back, not a second
    charge (FR-10). Status 201 is a new payment, 200 is a replay.
    """
    try:
        prepared = service.prepare_payment(
            db,
            customer_id=body.customer_id,
            service_id=body.service_id,
            account_ref=body.account_ref,
            bill_amount=body.bill_amount,
            idempotency_key=idempotency_key,
            agent_id=body.agent_id,
            device_token=body.device_token,
        )
        db.commit()  # step 1 is saved before we talk to the biller
    except (PaymentError, ValueError, TypeError) as error:
        db.rollback()
        raise _http_error(error) from error
    except Exception:
        db.rollback()
        raise

    if prepared.result.replayed:
        response.status_code = 200
        return _to_response(prepared.result)

    if not prepared.needs_biller_call:  # rejected by a fraud rule or by the balance
        service.publish_event_safely(prepared.event)
        return _to_response(prepared.result)

    biller_result = service.call_biller(
        biller_code=prepared.biller_code,
        reference=prepared.result.reference,
        bill_amount=prepared.result.bill_amount,
    )
    try:
        settled, event = service.settle_payment(
            db, prepared.result.reference, biller_result, device_token=body.device_token
        )
        db.commit()
    except Exception:
        # The payment stays SentToBiller; recover_stale_sent_payments makes it Unknown.
        db.rollback()
        raise
    service.publish_event_safely(event)  # the SMS never delays or breaks the payment
    return _to_response(settled)


@router.get("/payments/{reference}", response_model=PaymentDetailsResponse)
def get_payment(
    reference: str,
    db: Session = Depends(get_db),
    service: PaymentService = Depends(get_payment_service),
):
    """Support: find a payment by reference and see its full history (FR-20)."""
    try:
        payment, history = service.get_payment_details(db, reference)
    except PaymentNotFoundError as error:
        raise _http_error(error) from error
    return PaymentDetailsResponse(
        reference=payment.reference,
        state=payment.state,
        bill_amount=payment.bill_amount,
        fee_amount=payment.fee_amount,
        total_amount=payment.total_amount,
        biller_reference=payment.biller_reference,
        reason=payment.reason,
        customer_id=payment.customer_id,
        service_id=payment.service_id,
        account_ref=payment.account_ref,
        agent_id=payment.agent_id,
        history=[
            HistoryItem(
                from_state=h.from_state,
                to_state=h.to_state,
                reason=h.reason,
                created_at=h.created_at,
            )
            for h in history
        ],
    )


def _change_account(action: str, customer_id: int, body: AccountActionRequest, db, service):
    try:
        getattr(service, action)(
            db,
            customer_id=customer_id,
            actor_id=body.actor_id,
            actor_role="SUPPORT",
            reason=body.reason,
        )
        db.commit()
    except CustomerNotFoundError as error:
        db.rollback()
        raise _http_error(error) from error
    except IntegrityError as error:  # actor_id must be an existing account (audit log)
        db.rollback()
        raise HTTPException(422, "actor_id is not an existing account") from error
    except Exception:
        db.rollback()
        raise
    status = "BLOCKED" if action == "block_customer" else "ACTIVE"
    return {"customer_id": customer_id, "status": status}


@router.post("/customers/{customer_id}/block")
def block_customer(
    customer_id: int,
    body: AccountActionRequest,
    db: Session = Depends(get_db),
    service: PaymentService = Depends(get_payment_service),
):
    """Support: block an account (FR-21). The action is written to the audit log (FR-25)."""
    return _change_account("block_customer", customer_id, body, db, service)


@router.post("/customers/{customer_id}/unblock")
def unblock_customer(
    customer_id: int,
    body: AccountActionRequest,
    db: Session = Depends(get_db),
    service: PaymentService = Depends(get_payment_service),
):
    """Support: unblock an account and clear a temporary velocity block (FR-21)."""
    return _change_account("unblock_customer", customer_id, body, db, service)