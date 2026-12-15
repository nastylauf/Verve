from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from app.config import Settings
from app.database.session import connect
from app.payments import configured, process_event


@asynccontextmanager
async def lifespan(app):
    app.state.settings = Settings()
    engine, app.state.sessions = connect(app.state.settings)
    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class PaymentObject(BaseModel):
    id: UUID
    payment_id: UUID | None = None


class Notice(BaseModel):
    event: str
    object: PaymentObject


@app.get("/clubs/return", response_class=PlainTextResponse)
async def payment_return():
    return "вернись в бот Verve. после подтверждения оплаты бот пришлёт тетрадку."


@app.post("/clubs/webhook")
async def webhook(notice: Notice):
    if not configured(app.state.settings):
        raise HTTPException(503)
    if notice.event not in {"payment.succeeded", "payment.canceled", "refund.succeeded"}:
        return {}
    pid = notice.object.payment_id if notice.event == "refund.succeeded" else notice.object.id
    if not pid:
        raise HTTPException(400)
    try:
        await process_event(app.state.sessions, app.state.settings, notice.event, str(pid))
    except Exception:
        raise HTTPException(503) from None
    return {}
