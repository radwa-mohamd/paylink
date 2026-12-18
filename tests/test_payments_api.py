"""REST API of Payment Processing, on PostgreSQL with fake billers.

Covers FR-8, FR-9, FR-10, FR-20, FR-21 and the hard cases 1 (same payment twice),
2 (biller too slow), 3 (biller refuses) and 4 (balance covers only one payment).
"""
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.billers.base import BillerAdapter, BillerResult, BillInquiry, Outcome
from app.billers.factory import UnknownBiller
from app.database import get_db
from app.main import app
from app.payments.router import get_payment_service
from app.payments.service import PaymentService
from app.wallet.repository import add_entry, get_balances


class FakeBiller(BillerAdapter):
    def __init__(self, result):
        self.result = result
        self.pay_calls = 0

    def inquire(self, account_ref):
        return BillInquiry(amount_due=Decimal("350.00"))

    def pay(self, reference, amount):
        self.pay_calls += 1
        return self.result

    def query_status(self, reference):
        return self.result


class FakeFactory:
    def __init__(self, adapters):
        self.adapters = adapters

    def for_biller(self, code):
        if code not in self.adapters:
            raise UnknownBiller(code)
        return self.adapters[code]


class Setup:
    def __init__(self, db, biller_result):
        self.db = db
        token = uuid.uuid4().hex[:8]
        self.biller_name = f"ApiBiller{token}"
        self.biller = FakeBiller(biller_result)
        self.customer_id = db.execute(
            text(
                "INSERT INTO customers (name, phone, password_hash, account_type, "
                "verification_level, status) VALUES ('Sara', :p, 'h', 'CUSTOMER', 'BASIC', "
                "'ACTIVE') RETURNING customer_id"
            ),
            {"p": f"0155{token}"},
        ).scalar_one()
        self.wallet_id = db.execute(
            text("INSERT INTO wallets (customer_id) VALUES (:c) RETURNING wallet_id"),
            {"c": self.customer_id},
        ).scalar_one()
        add_entry(db, self.wallet_id, "TOP_UP", Decimal("500.00"))
        biller_id = db.execute(
            text("INSERT INTO billers (name) VALUES (:n) RETURNING biller_id"),
            {"n": self.biller_name},
        ).scalar_one()
        self.service_id = db.execute(
            text(
                "INSERT INTO services (biller_id, name, min_amount, max_amount) "
                "VALUES (:b, 'Electricity', 5.00, 10000.00) RETURNING service_id"
            ),
            {"b": biller_id},
        ).scalar_one()
        db.execute(
            text("INSERT INTO fee_rules (service_id, fee_type, fixed_amount) VALUES (:s, 'FIXED', 2.50)"),
            {"s": self.service_id},
        )
        db.flush()
        self.service = PaymentService(
            biller_factory=FakeFactory({self.biller_name.lower(): self.biller}),
            event_publisher=self.events.append,
            retry_scheduler=lambda *args: None,
        )

    events: list = []

    def body(self, amount="350.00"):
        return {
            "customer_id": self.customer_id,
            "service_id": self.service_id,
            "account_ref": "MTR-1",
            "bill_amount": amount,
        }


@pytest.fixture
def make(db):
    def build(biller_result=BillerResult(Outcome.CONFIRMED, biller_reference="EC-1")):
        setup = Setup(db, biller_result)
        setup.events = []
        setup.service._event_publisher = setup.events.append
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_payment_service] = lambda: setup.service
        setup.client = TestClient(app)
        return setup

    yield build
    app.dependency_overrides.clear()


def pay(setup, key="k-1", amount="350.00"):
    return setup.client.post("/payments", json=setup.body(amount), headers={"Idempotency-Key": key})


def test_inquiry_shows_amount_fee_and_total(make):
    s = make()
    response = s.client.post(
        "/bills/inquiry", json={"service_id": s.service_id, "account_ref": "MTR-1"}
    )
    assert response.status_code == 200
    assert response.json() == {
        "service_id": s.service_id,
        "biller_name": s.biller_name,
        "account_ref": "MTR-1",
        "bill_amount": "350.00",
        "fee_amount": "2.50",
        "total_amount": "352.50",
        "currency": "EGP",
    }


def test_inquiry_for_unknown_service_is_an_error(make):
    s = make()
    response = s.client.post("/bills/inquiry", json={"service_id": 999999, "account_ref": "X"})
    assert response.status_code == 503


def test_pay_a_bill_completes_charges_wallet_and_sends_event(make, db):
    s = make()
    response = pay(s)
    assert response.status_code == 201
    body = response.json()
    assert body["state"] == "Completed"
    assert body["total_amount"] == "352.50"
    assert body["biller_reference"] == "EC-1"
    assert get_balances(db, s.wallet_id) == (Decimal("147.50"), Decimal("0.00"))
    assert [e["event_type"] for e in s.events] == ["payment.completed"]


def test_hard_case_1_same_idempotency_key_charges_once(make, db):
    s = make()
    first = pay(s, key="same")
    second = pay(s, key="same")
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["reference"] == first.json()["reference"]
    assert second.json()["replayed"] is True
    assert s.biller.pay_calls == 1
    assert get_balances(db, s.wallet_id) == (Decimal("147.50"), Decimal("0.00"))


def test_same_key_with_other_amount_is_a_conflict(make):
    s = make()
    pay(s, key="same", amount="100.00")
    assert pay(s, key="same", amount="200.00").status_code == 409


def test_missing_idempotency_key_is_rejected(make):
    s = make()
    assert s.client.post("/payments", json=s.body()).status_code == 422


def test_hard_case_2_biller_gives_no_answer_payment_is_unknown_and_money_stays_held(make, db):
    s = make(BillerResult(Outcome.NO_ANSWER))
    response = pay(s)
    assert response.json()["state"] == "Unknown"
    assert get_balances(db, s.wallet_id) == (Decimal("147.50"), Decimal("352.50"))
    assert [e["event_type"] for e in s.events] == ["payment.unknown"]


def test_hard_case_3_biller_refuses_hold_is_released_and_reason_is_sent(make, db):
    s = make(BillerResult(Outcome.REFUSED, reason_code="ACCOUNT_CLOSED"))
    response = pay(s)
    assert response.json()["state"] == "Refunded"
    assert get_balances(db, s.wallet_id) == (Decimal("500.00"), Decimal("0.00"))
    assert s.events[0]["event_type"] == "payment.failed"
    assert s.events[0]["reason"] == "ACCOUNT_CLOSED"


def test_hard_case_4_balance_covers_only_one_payment(make, db):
    s = make()
    assert pay(s, key="a", amount="300.00").json()["state"] == "Completed"
    second = pay(s, key="b", amount="300.00")
    assert second.json()["state"] == "Rejected"
    assert second.json()["reason"] == "Insufficient wallet balance"
    available, held = get_balances(db, s.wallet_id)
    assert available >= 0 and held == 0


def test_payment_above_the_single_limit_is_rejected_with_a_reason(make):
    s = make()
    assert pay(s, amount="20000.00").status_code == 422


def test_unknown_customer_is_404(make):
    s = make()
    body = s.body()
    body["customer_id"] = 99999999
    response = s.client.post("/payments", json=body, headers={"Idempotency-Key": "z"})
    assert response.status_code == 404


def test_support_finds_a_payment_with_its_history(make):
    s = make()
    reference = pay(s).json()["reference"]
    response = s.client.get(f"/payments/{reference}")
    assert response.status_code == 200
    body = response.json()
    assert body["customer_id"] == s.customer_id
    assert [h["to_state"] for h in body["history"]] == [
        "Initiated", "FundsHeld", "SentToBiller", "Completed"
    ]


def test_unknown_reference_is_404(make):
    s = make()
    assert s.client.get("/payments/PL-NOPE").status_code == 404


def test_support_blocks_and_unblocks_an_account(make, db):
    s = make()
    staff = db.execute(
        text(
            "INSERT INTO customers (name, phone, password_hash, account_type, "
            "verification_level, status) VALUES ('Support', :p, 'h', 'CUSTOMER', 'VERIFIED', "
            "'ACTIVE') RETURNING customer_id"
        ),
        {"p": f"0166{uuid.uuid4().hex[:8]}"},
    ).scalar_one()
    blocked = s.client.post(
        f"/customers/{s.customer_id}/block", json={"actor_id": staff, "reason": "fraud report"}
    )
    assert blocked.json() == {"customer_id": s.customer_id, "status": "BLOCKED"}
    rejected = pay(s, key="blocked")
    assert rejected.json()["state"] == "Rejected"

    unblocked = s.client.post(
        f"/customers/{s.customer_id}/unblock", json={"actor_id": staff, "reason": "checked"}
    )
    assert unblocked.json()["status"] == "ACTIVE"
    assert pay(s, key="after").json()["state"] == "Completed"
    actions = db.execute(
        text("SELECT action FROM audit_logs WHERE target_id = :c ORDER BY 1"),
        {"c": s.customer_id},
    ).scalars().all()
    assert "ACCOUNT_BLOCK" in actions and "ACCOUNT_UNBLOCK" in actions


def test_block_with_an_unknown_actor_is_a_clear_error(make):
    s = make()
    response = s.client.post(
        f"/customers/{s.customer_id}/block", json={"actor_id": 99999999, "reason": "x"}
    )
    assert response.status_code == 422


def test_block_unknown_customer_is_404(make):
    s = make()
    response = s.client.post("/customers/99999999/block", json={"reason": "x"})
    assert response.status_code == 404