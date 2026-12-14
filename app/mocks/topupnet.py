"""TopUpNet mock server: answers "accepted" first, calls back later.

Run: uvicorn app.mocks.topupnet:app --port 9003
Control: POST /_control/send-callback {"reference": "PL-1", "status": "success", "times": 2}
         (times: 2 reproduces hard case 6, the duplicate callback)
"""
import json
import os

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from app.billers.callbacks import sign

app = FastAPI(title="TopUpNet mock")
topups: dict[str, dict] = {}


@app.post("/topups")
def create_topup(body: dict):
    if not str(body.get("reference", "")).strip():
        return JSONResponse({"status": "rejected", "error": "BAD_REFERENCE"}, status_code=422)
    topups[body["reference"]] = {"callback_url": body["callback_url"], "status": "pending"}
    return JSONResponse({"status": "accepted"}, status_code=202)


@app.get("/topups/{reference}")
def topup_status(reference: str):
    if reference not in topups:
        raise HTTPException(404, "unknown reference")
    return {"status": topups[reference]["status"]}


@app.post("/_control/send-callback")
def send_callback(body: dict):
    reference = body["reference"]
    topups[reference]["status"] = body["status"]
    raw = json.dumps({"reference": reference, "status": body["status"]}).encode()
    secret = os.environ.get("TOPUPNET_CALLBACK_SECRET", "dev-secret")
    sent = []
    for _ in range(int(body.get("times", 1))):
        response = httpx.post(
            topups[reference]["callback_url"],
            content=raw,
            headers={"x-signature": sign(secret, raw), "content-type": "application/json"},
        )
        sent.append(response.status_code)
    return {"sent": sent}
