"""ElectroCo mock server. It can be told to answer slowly or to refuse.

Run: uvicorn app.mocks.electroco:app --port 9001
Control: POST /_control {"delay_seconds": 12} or {"refuse": true}
"""
import asyncio

from fastapi import FastAPI
from fastapi.responses import JSONResponse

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
