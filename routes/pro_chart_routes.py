"""Public, read-only Pro Chart page and analysis APIs."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from services.instrument_registry import instrument_registry
from services.pro_chart.engine import pro_chart_engine

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Pro Chart"])
templates = Jinja2Templates(directory=str(Path(__file__).resolve().parents[1] / "templates"))


def _instrument_context(key: str) -> dict[str, Any]:
    entry = instrument_registry.get(key) or {}
    return {
        "instrument_key": key,
        "trading_symbol": entry.get("trading_symbol") or key,
        "underlying": entry.get("underlying") or "",
        "expiry": entry.get("expiry"),
        "strike_price": entry.get("strike_price"),
        "instrument_type": entry.get("strike_type") or entry.get("instrument_type") or "",
    }


@router.get("/pro-chart", response_class=HTMLResponse)
def pro_chart_empty(request: Request):
    return templates.TemplateResponse(
        request=request, name="pro_chart.html",
        context={"instrument": _instrument_context(""), "app_name": "NG7"},
    )


@router.get("/pro-chart/{instrument_key:path}", response_class=HTMLResponse)
def pro_chart_page(request: Request, instrument_key: str):
    key = str(instrument_key or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="instrument_key is required")
    entry = instrument_registry.get(key)
    if entry is None:
        try:
            instrument_registry.register_adhoc(key)
        except Exception:
            logger.exception("[pro-chart] instrument registration failed: %s", key)
    return templates.TemplateResponse(
        request=request, name="pro_chart.html",
        context={"instrument": _instrument_context(key), "app_name": "NG7"},
    )


@router.post("/api/pro-chart/analyze")
async def analyze(request: Request):
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise ValueError("JSON object required")
        key = str(payload.get("instrument_key") or "").strip()
        candles = payload.get("candles")
        filters = payload.get("filters") or {}
        instrument_meta = payload.get("instrument_meta") or {}
        if not key:
            raise ValueError("instrument_key is required")
        result = pro_chart_engine.analyze(key, candles, filters, instrument_meta)
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("[pro-chart] analysis failed")
        raise HTTPException(status_code=500, detail=f"Pro Chart analysis failed: {type(exc).__name__}") from exc


@router.get("/api/pro-chart/signals")
def signal_history(instrument_key: str, limit: int = 100):
    key = str(instrument_key or "").strip()
    if not key:
        raise HTTPException(status_code=422, detail="instrument_key is required")
    items = pro_chart_engine.signals(key, limit)
    return {"status": "ok", "instrument_key": key, "items": items, "count": len(items)}
