from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.billers.dependencies import get_outcome_port, get_payment_query_port
from app.database import get_db
from app.main import app
from app.reconciliation.models import PaymentRecord
from tests.helpers import FakeOutcomePort, make_biller

DAY = "2026-12-13"
CSV = "reference,amount,status\nPL-1,100.00,PAID\nPL-2,50.00,PAID\n"


class FakeQueryPort:
    def __init__(self, payments):
        self.payments = payments

    def payments_for(self, biller_id, day):
        assert day == date.fromisoformat(DAY)
        return self.payments


@pytest.fixture
def client(db):
    port = FakeOutcomePort()
    query = FakeQueryPort(
        [
            PaymentRecord(1, "PL-1", Decimal("100.00"), "Completed"),
            PaymentRecord(2, "PL-2", Decimal("50.00"), "Failed"),
            PaymentRecord(3, "PL-3", Decimal("20.00"), "Unknown"),
        ]
    )
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_outcome_port] = lambda: port
    app.dependency_overrides[get_payment_query_port] = lambda: query
    test_client = TestClient(app)
    test_client.port = port
    test_client.biller_id = make_biller(db, "Recon")
    yield test_client
    app.dependency_overrides.clear()


def upload(client, text=CSV):
    return client.post(
        "/reconciliation/settlement-files",
        params={"biller_id": client.biller_id, "file_date": DAY},
        content=text,
        headers={"content-type": "text/csv"},
    )


def test_upload_run_and_read_the_report(client):
    file_id = upload(client).json()["file_id"]

    run = client.post(f"/reconciliation/settlement-files/{file_id}/run")
    report = client.get(f"/reconciliation/reports/{run.json()['report_id']}").json()

    assert run.status_code == 201
    assert report["total_rows"] == 2
    assert [(d["type"], d["biller_reference"]) for d in report["differences"]] == [
        ("STATUS", "PL-2")
    ]
    # PL-3 was Unknown and is not in the file, so it is reported as refused
    assert [ref for ref, _ in client.port.calls] == ["PL-3"]


def test_running_the_same_file_twice_is_a_conflict(client):
    file_id = upload(client).json()["file_id"]

    client.post(f"/reconciliation/settlement-files/{file_id}/run")
    again = client.post(f"/reconciliation/settlement-files/{file_id}/run")

    assert again.status_code == 409
    assert len(client.port.calls) == 1


def test_bad_file_is_a_422(client):
    assert upload(client, "reference,amount\nA,1\n").status_code == 422


def test_unknown_biller_is_a_404(client):
    response = client.post(
        "/reconciliation/settlement-files",
        params={"biller_id": 99999999, "file_date": DAY},
        content=CSV,
        headers={"content-type": "text/csv"},
    )

    assert response.status_code == 404


def test_support_can_review_a_difference(client):
    file_id = upload(client).json()["file_id"]
    client.post(f"/reconciliation/settlement-files/{file_id}/run")

    open_items = client.get("/reconciliation/differences", params={"review_status": "OPEN"}).json()
    mine = [d for d in open_items if d["biller_reference"] == "PL-2"]
    reviewed = client.patch(
        f"/reconciliation/differences/{mine[0]['difference_id']}",
        json={"review_status": "REVIEWED"},
    )

    assert reviewed.status_code == 200
    assert reviewed.json()["review_status"] == "REVIEWED"


def test_unknown_report_is_a_404(client):
    assert client.get("/reconciliation/reports/99999999").status_code == 404


def test_the_run_reads_payments_through_payment_processing(db):
    app.dependency_overrides[get_db] = lambda: db
    try:
        test_client = TestClient(app)
        biller_id = make_biller(db, "Recon")
        file_id = test_client.post(
            "/reconciliation/settlement-files",
            params={"biller_id": biller_id, "file_date": DAY},
            content=CSV,
            headers={"content-type": "text/csv"},
        ).json()["file_id"]

        response = test_client.post(f"/reconciliation/settlement-files/{file_id}/run")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 201
    assert "report_id" in response.json()