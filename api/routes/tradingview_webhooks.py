"""Single endpoint for all TradingView alert payloads."""
import json
import secrets
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from core.config import (TIMEZONE, TRADINGVIEW_WEBHOOK_SECRET,
                         TRADINGVIEW_WEBHOOK_STORAGE_DIR)
from services.tradingview_webhook_service import (
    TradingViewWebhookService, WebhookStorageError,
)

router = APIRouter(prefix="/api/webhooks", tags=["TradingView webhooks"])


def _service() -> TradingViewWebhookService:
    from core.mongo_client import get_mongo_db
    return TradingViewWebhookService(
        db=get_mongo_db(),
        storage_dir=TRADINGVIEW_WEBHOOK_STORAGE_DIR,
        timezone_name=TIMEZONE,
    )


@router.post("/tradingview")
async def receive_tradingview_webhook(
    request: Request,
    x_webhook_secret: str | None = Header(default=None, alias="X-Webhook-Secret"),
):
    """Accept supertrend, XM-levels, and legacy exit payloads at one URL."""
    if TRADINGVIEW_WEBHOOK_SECRET and not secrets.compare_digest(
        (x_webhook_secret or request.query_params.get("secret", "")),
        TRADINGVIEW_WEBHOOK_SECRET
    ):
        raise HTTPException(status_code=401, detail="Invalid webhook secret")

    raw_body = await request.body()
    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = {"_malformed_json": raw_body.decode("utf-8", errors="replace")}

    if not isinstance(payload, dict):
        payload = {"_invalid_json_root": payload}

    try:
        result = _service().ingest(payload)
    except WebhookStorageError as exc:
        # The service has already attempted the local durable archive.
        raise HTTPException(status_code=503, detail=f"Webhook storage incomplete: {exc}") from exc
    status_code = 202 if result["status"] == "unprocessed" else 200
    return JSONResponse(status_code=status_code, content={"ok": True, **result})
