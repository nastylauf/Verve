import asyncio
from collections import deque
from contextlib import asynccontextmanager
from time import monotonic
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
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


class Admission:
    def __init__(self):
        self.active = 0
        self.starts = deque()

    @asynccontextmanager
    async def accept(self, settings):
        now = monotonic()
        while self.starts and self.starts[0] <= now - 1:
            self.starts.popleft()
        if (
            self.active >= settings.webhook_parallel
            or len(self.starts) >= settings.webhook_per_second
        ):
            raise HTTPException(503, headers={"Retry-After": "1"})
        self.starts.append(now)
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1


admission = Admission()


@app.post("/clubs/webhook")
async def receive(request: Request):
    async with admission.accept(app.state.settings):
        body = bytearray()
        try:
            async with asyncio.timeout(5):
                async for chunk in request.stream():
                    if len(body) + len(chunk) > 262144:
                        raise HTTPException(413)
                    body.extend(chunk)
            notice = Notice.model_validate_json(body)
        except TimeoutError:
            raise HTTPException(408) from None
        except ValueError:
            raise HTTPException(400) from None
        return await webhook(notice)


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
