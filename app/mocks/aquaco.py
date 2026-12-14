"""AquaCo mock server: XML over HTTP, slow, own error codes.

Run: uvicorn app.mocks.aquaco:app --port 9002
Control: POST /_control {"delay_seconds": 3, "bill_amount": "120.00", "error_code": "AQ-103"}
"""
import asyncio
from decimal import Decimal
from xml.etree import ElementTree as ET

from fastapi import FastAPI, Request, Response

app = FastAPI(title="AquaCo mock")
state = {"delay_seconds": 3.0, "bill_amount": "120.00", "error_code": None}
payments: dict[str, str] = {}


def xml(body: str) -> Response:
    return Response(content=body, media_type="application/xml")


@app.post("/_control")
def control(body: dict):
    state.update(body)
    return state


@app.get("/bill")
async def bill(account: str):
    await asyncio.sleep(state["delay_seconds"])
    return xml(f"<BillResponse><AmountDue>{state['bill_amount']}</AmountDue></BillResponse>")


@app.post("/payments")
async def pay(request: Request):
    await asyncio.sleep(state["delay_seconds"])
    root = ET.fromstring((await request.body()).decode())
    reference, amount = root.findtext("Reference"), Decimal(root.findtext("Amount"))
    code = state["error_code"]
    if code is None and amount > Decimal(state["bill_amount"]):
        code = "AQ-102"  # AquaCo rejects payments above the bill amount
    if code:
        return xml(f"<PaymentResponse><Status>ERROR</Status><ErrorCode>{code}</ErrorCode></PaymentResponse>")
    payments[reference] = "OK"
    return xml(f"<PaymentResponse><Status>OK</Status><Id>AQ-{reference}</Id></PaymentResponse>")


@app.get("/payments/{reference}")
def payment_status(reference: str):
    if reference in payments:
        return xml(f"<PaymentResponse><Status>OK</Status><Id>AQ-{reference}</Id></PaymentResponse>")
    return xml("<PaymentResponse><Status>ERROR</Status><ErrorCode>AQ-101</ErrorCode></PaymentResponse>")
