from decimal import Decimal

import pytest

from app.billers.aquaco import AquaCoAdapter
from app.billers.base import BillerAdapter, BillerResult, BillInquiry, Outcome
from app.billers.electroco import ElectroCoAdapter
from app.billers.factory import BillerAdapterFactory, UnknownBiller, register_adapter


def test_builds_the_adapters_named_in_the_configuration():
    factory = BillerAdapterFactory(
        {
            "electroco": {"type": "electroco", "base_url": "http://e", "timeout_seconds": 10},
            "aquaco": {"type": "aquaco", "base_url": "http://a", "timeout_seconds": 10},
        }
    )

    assert isinstance(factory.for_biller("electroco"), ElectroCoAdapter)
    assert isinstance(factory.for_biller("aquaco"), AquaCoAdapter)


def test_same_adapter_instance_is_reused():
    factory = BillerAdapterFactory(
        {"electroco": {"type": "electroco", "base_url": "http://e", "timeout_seconds": 10}}
    )

    assert factory.for_biller("electroco") is factory.for_biller("electroco")


def test_unknown_biller_is_an_error():
    with pytest.raises(UnknownBiller):
        BillerAdapterFactory({}).for_biller("nobody")


def test_new_biller_needs_only_a_new_adapter_and_configuration():
    """Hard case 8: no existing module changes, the factory is not edited."""

    @register_adapter("fakepay")
    class FakePayAdapter(BillerAdapter):
        def inquire(self, account_ref):
            return BillInquiry(Decimal("1.00"))

        def pay(self, reference, amount):
            return BillerResult(Outcome.CONFIRMED)

        def query_status(self, reference):
            return BillerResult(Outcome.CONFIRMED)

    factory = BillerAdapterFactory({"fakepay": {"type": "fakepay"}})

    assert factory.for_biller("fakepay").pay("R1", Decimal("5.00")).outcome == Outcome.CONFIRMED
