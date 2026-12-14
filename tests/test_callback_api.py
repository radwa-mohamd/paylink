import json

import pytest
from fastapi.testclient import TestClient

from app.billers.callbacks import sign
from app.billers.dependencies import get_callback_secret, get_outcome_port, get_topupnet_biller_id
from app.database import get_db
from app.main import app
from tests.helpers import FakeOutcomePort, make_biller


@pytest.fixture
def client(db):
    port = FakeOutcomePort()
    biller_id = make_biller(db, "TopUpNet")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_outcome_port] = lambda: port
    app.dependency_overrides[get_callback_secret] = lambda: "s3cret"
    app.dependency_overrides[get_topupnet_biller_id] = lambda: biller_id
    test_client = TestClient(app)
    test_client.port = port
    yield test_client
    app.dependency_overrides.clear()


def post(client, payload, secret="s3cret"):
    raw = json.dumps(payload).encode()
    return client.post(
        "/callbacks/topupnet",
        content=raw,
        headers={"x-signature": sign(secret, raw), "content-type": "application/json"},
    )


def test_valid_callback_is_accepted(client):
    response = post(client, {"reference": "PL-1", "status": "success"})

    assert response.status_code == 200
    assert response.json() == {"result": "PROCESSED"}
    assert len(client.port.calls) == 1


def test_duplicate_callback_gets_200_and_changes_nothing(client):
    post(client, {"reference": "PL-1", "status": "success"})
    response = post(client, {"reference": "PL-1", "status": "success"})

    assert response.status_code == 200
    assert response.json() == {"result": "DUPLICATE"}
    assert len(client.port.calls) == 1


def test_forged_callback_is_a_401(client):
    response = post(client, {"reference": "PL-1", "status": "success"}, secret="wrong")

    assert response.status_code == 401
    assert client.port.calls == []


def test_malformed_callback_is_a_422(client):
    assert post(client, {"reference": "PL-1"}).status_code == 422
