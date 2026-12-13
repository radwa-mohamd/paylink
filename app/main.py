
from fastapi import FastAPI

from app.catalog.router import router as catalog_router
from app.wallet.router import router as wallet_router
from app.notifications.router import router as notifications_router

app = FastAPI(title="PayLink", version="0.1.0")

app.include_router(wallet_router)
app.include_router(catalog_router)
app.include_router(notifications_router)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
