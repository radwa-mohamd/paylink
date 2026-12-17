"""ElectroCo mock server. It can be told to answer slowly or to refuse.

Run: uvicorn app.mocks.electroco:app --port 9001
Control: POST /_control {"delay_seconds": 12} or {"refuse": true}
"""
import asyncio
import hmac
import json
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.billers.electroco import sign_v2

SECRET = os.environ.get("ELECTROCO_SECRET", "dev-electroco-secret")

app = FastAPI(title="ElectroCo mock")
state = {"delay_seconds": 0.0, "refuse": False}
payments: dict[str, dict] = {}


@app.post("/_control")
def control(body: dict):
    state.update(body)
    return state


@app.get("/bills")
def bill(meter_number: str):
    return {"meter_number": meter_number, "amount_due": "350.00"}


@app.post("/payments")
async def pay(body: dict):
    await asyncio.sleep(state["delay_seconds"])
    if state["refuse"]:
        return JSONResponse({"status": "refused", "error": "E_REFUSED"}, status_code=422)
    payments[body["reference"]] = body
    return {"status": "paid", "id": f"EC-{body['reference']}"}


@app.get("/payments/{reference}")
def payment_status(reference: str):
    if reference in payments:
        return {"status": "paid", "id": f"EC-{reference}"}
    return JSONResponse({"status": "not_found", "error": "E_NOT_FOUND"}, status_code=404)


# ---------------------------------------------------------------- API v2 (signed)


def _target(request: Request) -> str:
    query = request.url.query
    return request.url.path + (f"?{query}" if query else "")


def _signature_ok(request: Request, body: str) -> bool:
    timestamp = request.headers.get("x-timestamp", "")
    signature = request.headers.get("x-signature", "")
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > 300:
        return False
    expected = sign_v2(SECRET, timestamp, request.method, _target(request), body)
    return hmac.compare_digest(expected, signature)


def _unauthorised() -> JSONResponse:
    return JSONResponse({"result": "FAILED", "error_code": "BAD_SIGNATURE"}, status_code=401)


@app.get("/v2/bills")
async def bill_v2(request: Request, meter: str):
    if not _signature_ok(request, ""):
        return _unauthorised()
    return {"meter": meter, "amount_due_piasters": 35000}


@app.post("/v2/payments")
async def pay_v2(request: Request):
    raw = (await request.body()).decode()
    if not _signature_ok(request, raw):
        return _unauthorised()
    await asyncio.sleep(state["delay_seconds"])
    body = json.loads(raw)
    if state["refuse"]:
        return JSONResponse({"result": "FAILED", "error_code": "E_REFUSED"}, status_code=422)
    payments[body["transaction_ref"]] = body
    return {"result": "SUCCESS", "transaction_id": f"EC-{body['transaction_ref']}"}


@app.get("/v2/payments/{reference}")
async def payment_status_v2(request: Request, reference: str):
    if not _signature_ok(request, ""):
        return _unauthorised()
    if reference in payments:
        return {"result": "SUCCESS", "transaction_id": f"EC-{reference}"}
    return JSONResponse({"result": "FAILED", "error_code": "NOT_FOUND"}, status_code=404)
