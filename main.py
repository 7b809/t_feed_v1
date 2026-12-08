"""FastAPI entry point for sandbox_v1 — Upstox order execution service."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from api.external_routes._common import sanitize_external_payload
from core.response_sanitizer import sanitize_public_payload
from api.routes.backups import router as backups_router
from api.routes.gtt import router as gtt_router
from api.routes.orders import router as orders_router
from api.routes.portfolio import router as portfolio_router
from api.routes.index_signals import router as index_signals_router
from api.external_routes.index_signals import router as external_index_signals_router
# NEW: external order-mutation API now lives in its own package (was: api.routes.external_orders)
from api.external_routes import router as external_orders_router
from core.config import (
    API_HOST, API_PORT, MONGO_DB_NAME, ORDERS_COLLECTION, PROJECT_ROOT,
    ORDERFLOW_CLEANUP_ENABLED, TRADING_ENABLED, UPSTOX_SANDBOX,
)
from core.logger import get_logger
from core.mongo_client import close_mongo_connection, get_mongo_db
from core.telegram_notifier import notify_event
from core.token_service import get_token_status
from services.mega_backup_scheduler import start_mega_backup_scheduler, stop_mega_backup_scheduler
from services.token_check_scheduler import start_token_check_scheduler, stop_token_check_scheduler
from services.index_signal_auto_trade_scheduler import (
    start_index_signal_auto_trade_scheduler,
    stop_index_signal_auto_trade_scheduler,
)

logger = get_logger(__file__)
TEMPLATES = Jinja2Templates(directory=str(PROJECT_ROOT / "templates"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "Starting Upstox Order Service | sandbox=%s | trading_enabled=%s | bind=%s:%s",
        UPSTOX_SANDBOX, TRADING_ENABLED, API_HOST, API_PORT,
    )
    get_mongo_db()
    start_mega_backup_scheduler()
    start_token_check_scheduler()
    start_index_signal_auto_trade_scheduler()
    notify_event("Sandbox service started", [
        f"Port: {API_PORT}",
        "Upstox mode: " + ("Sandbox" if UPSTOX_SANDBOX else "Live"),
        f"Trading enabled: {TRADING_ENABLED}",
    ], "STARTUP")
    try:
        yield
    finally:
        logger.info("Stopping Upstox Order Service")
        notify_event("Sandbox service stopped", [f"Port: {API_PORT}"], "WARNING")
        stop_index_signal_auto_trade_scheduler()
        stop_token_check_scheduler()
        stop_mega_backup_scheduler()
        close_mongo_connection()


app = FastAPI(
    title="Upstox Order Service",
    description="Responsive order dashboard, BUY order and GTT execution API.",
    version="1.3.1",   # external broker-response sanitization
    lifespan=lifespan,
)


@app.middleware("http")
async def sanitize_external_api_responses(request: Request, call_next):
    """Sanitize every JSON response before it leaves the application.

    External broker metadata is filtered on the external API surface. All JSON
    responses (internal and external) then pass through the shared filesystem
    path sanitizer. Application storage paths and server-side logs are unchanged.
    """
    response = await call_next(request)
    content_type = response.headers.get("content-type", "")
    if "application/json" not in content_type.lower():
        return response

    # Starlette response.body_iterator is an async iterator. Collect its
    # chunks explicitly before joining; bytes.join() cannot consume an
    # asynchronous generator expression.
    body_chunks: list[bytes] = []
    async for chunk in response.body_iterator:
        if isinstance(chunk, bytes):
            body_chunks.append(chunk)
        elif isinstance(chunk, str):
            body_chunks.append(chunk.encode("utf-8"))
        else:
            body_chunks.append(bytes(chunk))
    body = b"".join(body_chunks)
    try:
        payload = json.loads(body) if body else None
    except (TypeError, ValueError):
        # Do not alter an unexpected non-JSON body.
        headers = {
            key: value for key, value in response.headers.items()
            if key.lower() not in {"content-length", "transfer-encoding"}
        }
        return Response(
            content=body,
            status_code=response.status_code,
            headers=headers,
            media_type=content_type,
        )

    headers = {
        key: value for key, value in response.headers.items()
        if key.lower() not in {
            "content-length", "content-type", "transfer-encoding", "content-encoding"
        }
    }
    if request.url.path.startswith("/api/external/"):
        payload = sanitize_external_payload(payload)

    return JSONResponse(
        content=sanitize_public_payload(payload),
        status_code=response.status_code,
        headers=headers,
        background=response.background,
    )


app.mount("/static", StaticFiles(directory=str(PROJECT_ROOT / "static")), name="static")
app.include_router(orders_router)
app.include_router(portfolio_router)
app.include_router(index_signals_router)
app.include_router(external_index_signals_router)
app.include_router(backups_router)
app.include_router(gtt_router)
# External order-mutation API — now serves /api/external/v1/{orders,gtt,portfolio}/*
# from api/external_routes/ (orders.py, gtt.py, portfolio.py, _common.py).
app.include_router(external_orders_router)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def dashboard(request: Request):
    return TEMPLATES.TemplateResponse(
        request=request, name="dashboard.html",
        context={"request": request, "active_page": "dashboard"},
    )


@app.get("/buy", response_class=HTMLResponse, include_in_schema=False)
def buy_page(request: Request):
    return TEMPLATES.TemplateResponse(
        request=request, name="buy.html",
        context={"request": request, "active_page": "buy"},
    )


@app.get("/gtt", response_class=HTMLResponse, include_in_schema=False)
def gtt_page(request: Request):
    return TEMPLATES.TemplateResponse(
        request=request, name="gtt.html",
        context={"request": request, "active_page": "gtt"},
    )


@app.get("/health", tags=["system"])
def health():
    db_ok = True
    try:
        get_mongo_db().command("ping")
    except Exception:
        logger.exception("Health check: MongoDB ping failed")
        db_ok = False
    return {
        "status": "ok" if db_ok else "degraded",
        "service": "sandbox_v1",
        "port": API_PORT,
        "upstox_sandbox": UPSTOX_SANDBOX,
        "trading_enabled": TRADING_ENABLED,
        "orderflow_cleanup_enabled": ORDERFLOW_CLEANUP_ENABLED,
        "database": MONGO_DB_NAME,
        "database_ok": db_ok,
        "orders_collection": ORDERS_COLLECTION,
    }


@app.get("/health/token", tags=["system"])
def health_token():
    status = get_token_status()
    return JSONResponse(status_code=200 if status.get("valid") else 503, content=status)


@app.get("/docs-info", tags=["system"])
def root_info():
    return {"service": "Upstox Order Service", "docs": "/docs", "health": "/health"}
