import json

from sqlalchemy import text

from app.billers.base import Outcome
from app.billers.callbacks import CallbackResult, TopUpNetCallbackHandler, sign
from tests.helpers import FakeOutcomePort, make_biller

SECRET = "test-secret"


def body(reference="PL-3001", status="success"):
    return json.dumps({"reference": reference, "status": status}).encode()


def setup(db):
    biller_id = make_biller(db, "TopUpNet")
    port = FakeOutcomePort()
    return TopUpNetCallbackHandler(db, biller_id, SECRET, port), port, biller_id


def log_rows(db, biller_id):
    return db.execute(
        text(
            "SELECT is_duplicate, signature_valid FROM callback_logs "
            "WHERE biller_id = :b ORDER BY callback_id"
        ),
        {"b": biller_id},
    ).all()


def test_success_callback_is_reported_once_and_logged(db):
    handler, port, biller_id = setup(db)
    raw = body()

    result = handler.handle(raw, sign(SECRET, raw))

    assert result == CallbackResult.PROCESSED
    assert [(ref, r.outcome) for ref, r in port.calls] == [("PL-3001", Outcome.CONFIRMED)]
    assert log_rows(db, biller_id) == [(False, True)]


def test_failed_callback_is_a_refusal(db):
    handler, port, _ = setup(db)
    raw = body(status="failed")

    handler.handle(raw, sign(SECRET, raw))

    assert port.calls[0][1].outcome == Outcome.REFUSED


def test_duplicate_callback_is_ignored_and_logged(db):
    """Hard case 6: TopUpNet calls the callback twice with success."""
    handler, port, biller_id = setup(db)
    raw = body()

    first = handler.handle(raw, sign(SECRET, raw))
    second = handler.handle(raw, sign(SECRET, raw))

    assert (first, second) == (CallbackResult.PROCESSED, CallbackResult.DUPLICATE)
    assert len(port.calls) == 1
    assert log_rows(db, biller_id) == [(False, True), (True, True)]


def test_wrong_signature_is_rejected_and_logged(db):
    handler, port, biller_id = setup(db)

    result = handler.handle(body(), "not-the-signature")

    assert result == CallbackResult.INVALID_SIGNATURE
    assert port.calls == []
    assert log_rows(db, biller_id) == [(False, False)]


def test_missing_signature_is_rejected(db):
    handler, port, _ = setup(db)

    assert handler.handle(body(), None) == CallbackResult.INVALID_SIGNATURE
    assert port.calls == []


def test_bad_signature_does_not_block_the_real_callback(db):
    handler, port, _ = setup(db)
    raw = body()

    handler.handle(raw, "forged")
    result = handler.handle(raw, sign(SECRET, raw))

    assert result == CallbackResult.PROCESSED
    assert len(port.calls) == 1


def test_malformed_body_is_rejected(db):
    handler, port, _ = setup(db)
    raw = b'{"reference": "PL-1"}'

    assert handler.handle(raw, sign(SECRET, raw)) == CallbackResult.MALFORMED
    assert port.calls == []
