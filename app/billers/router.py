from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.billers.callbacks import CallbackResult, TopUpNetCallbackHandler
from app.billers.dependencies import get_callback_secret, get_outcome_port, get_topupnet_biller_id
from app.database import get_db

router = APIRouter(tags=["biller integration"])

STATUS_FOR = {
    CallbackResult.PROCESSED: 200,
    CallbackResult.DUPLICATE: 200,  # the biller must not retry a duplicate
    CallbackResult.INVALID_SIGNATURE: 401,
    CallbackResult.MALFORMED: 422,
}


@router.post("/callbacks/topupnet")
async def topupnet_callback(
    request: Request,
    x_signature: str | None = Header(default=None),
    db=Depends(get_db),
    biller_id: int = Depends(get_topupnet_biller_id),
    secret: str = Depends(get_callback_secret),
    port=Depends(get_outcome_port),
):
    body = await request.body()

    def work():
        result = TopUpNetCallbackHandler(db, biller_id, secret, port).handle(body, x_signature)
        db.commit()  # the log is kept even when the callback is rejected
        return result

    result = await run_in_threadpool(work)
    return JSONResponse({"result": result.value}, status_code=STATUS_FOR[result])
