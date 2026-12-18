from fastapi import FastAPI

from app.catalog.router import router as catalog_router
from app.wallet.router import router as wallet_router
from app.notifications.router import router as notifications_router
from app.billers.router import router as billers_router
from app.reconciliation.router import router as reconciliation_router
from app.payments.router import router as payments_router

app = FastAPI(title="PayLink", version="0.1.0")

app.include_router(wallet_router)
app.include_router(catalog_router)
app.include_router(billers_router)
app.include_router(reconciliation_router)
app.include_router(notifications_router)
app.include_router(payments_router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}