"""FastAPI application. Run with: uvicorn app.main:app --port 8000 (ONE worker: the collaboration
hub keeps live documents in this process)."""
from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .ai.service import mark_interrupted_on_startup
from .collab import hub
from .config import settings
from .routers import ai, auth, drafts, evidence, files, matters, reviews

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("lex")

_SEARCH_TERM = re.compile(r"([?&]q=)[^&\s\"]*")


class RedactSearchTerms(logging.Filter):
    """Keep what users search for out of the operational access log (search terms can be client
    names or other confidential text). Only the `q=` value is replaced; ids and paths stay visible."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_SEARCH_TERM.sub(r"\1<redacted>", a) if isinstance(a, str) else a for a in record.args)
        return True


def install_log_redaction() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactSearchTerms) for f in access.filters):
        access.addFilter(RedactSearchTerms())


@asynccontextmanager
async def lifespan(app: FastAPI):
    install_log_redaction()  # after uvicorn has configured its own loggers
    hub.loop = asyncio.get_running_loop()
    await asyncio.to_thread(mark_interrupted_on_startup)
    sweeper = asyncio.create_task(hub.sweep())
    log.info("LexWorkspace API ready")
    yield
    sweeper.cancel()


app = FastAPI(title="LexWorkspace API", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.cors_origins),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    if request.url.path.startswith("/api/") and "Cache-Control" not in resp.headers:
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "Internal error. Nothing was changed by the failed step."}, status_code=500)


for r in (auth.router, matters.router, files.router, drafts.router, reviews.router, evidence.router, ai.router):
    app.include_router(r)


@app.get("/api/health")
def health():
    return {"ok": True}


@app.websocket("/ws/collab/{branch_id}")
async def ws_collab(websocket: WebSocket, branch_id: str):
    await hub.collab_endpoint(websocket, branch_id)


@app.websocket("/ws/events")
async def ws_events(websocket: WebSocket):
    await hub.events_endpoint(websocket)
