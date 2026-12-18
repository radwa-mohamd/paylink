"""FastAPI dependencies for Biller Integration and Reconciliation.

What a biller said goes out as a `biller.outcome` event (see app/billers/events.py).
Reconciliation reads payments through `PaymentQueryPortAdapter` of Payment Processing.
Tests replace both ports with fakes.
"""
import os
from functools import lru_cache

from fastapi import Depends, HTTPException
from sqlalchemy import text

from app.billers.events import BrokerOutcomePort
from app.billers.factory import BillerAdapterFactory, load_config
from app.billers.ports import PaymentOutcomePort, PaymentQueryPort
from app.database import get_db


def get_outcome_port() -> PaymentOutcomePort:
    """What a biller said is published as an event. Payment Processing consumes it."""
    return BrokerOutcomePort()


def get_payment_query_port(db=Depends(get_db)) -> PaymentQueryPort:
    """Reconciliation reads PayLink's payments through Payment Processing."""
    from app.payments.service import PaymentQueryPortAdapter  # local import: no import cycle

    return PaymentQueryPortAdapter(db)


def get_callback_secret() -> str:
    secret = os.environ.get("TOPUPNET_CALLBACK_SECRET")
    if not secret:
        raise HTTPException(503, "TOPUPNET_CALLBACK_SECRET is not configured")
    return secret


def get_topupnet_biller_id(db=Depends(get_db)) -> int:
    biller_id = db.execute(
        text("SELECT biller_id FROM billers WHERE name = 'TopUpNet'")
    ).scalar_one_or_none()
    if biller_id is None:
        raise HTTPException(503, "TopUpNet is not in the biller catalog")
    return biller_id


@lru_cache
def get_biller_factory() -> BillerAdapterFactory:
    return BillerAdapterFactory(load_config())