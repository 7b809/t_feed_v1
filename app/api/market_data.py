"""Unified read-only market-data API for index and option-chain indicators."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request

from app.config import INDEX_METADATA, settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/market-data", tags=["market-data"])


def _today() -> date:
    return datetime.now(ZoneInfo(settings.market_timezone)).date()


def _resolve_index(raw: str) -> tuple[str, dict[str, Any]]:
    wanted = (raw or "").strip().upper()
    for key, metadata in INDEX_METADATA.items():
        aliases = {
            key.upper(),
            str(metadata.get("canonical") or "").upper(),
            str(metadata.get("folder") or "").upper(),
            str(metadata.get("trading_symbol") or "").upper(),
        }
        if wanted in aliases:
            return key, dict(metadata)
    raise HTTPException(
        status_code=422,
        detail=f"Unsupported index {raw!r}. Supported indexes: "
        + ", ".join(str(meta.get("canonical")) for meta in INDEX_METADATA.values()),
    )


def _read_json(path: Any) -> dict[str, Any] | None:
    if not path:
        return None
    try:
        candidate = Path(path)
        if not candidate.is_file():
            return None
        payload = json.loads(candidate.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else None
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        logger.exception("Could not read market-data snapshot path=%s", path)
        return None


def _option_chain_snapshot(service: Any, today: date) -> dict[str, Any]:
    """Read the scheduled NIFTY option-chain snapshots without triggering API work."""
    active_date = getattr(service, "active_date", None)
    selected = list(getattr(service, "selected", None) or [])
    metadata = dict(getattr(service, "metadata", None) or {})
    # File paths are an internal persistence detail, not a client-facing
    # WebSocket instrument catalog.
    metadata.pop("files", None)
    if active_date != today or not selected:
        return {
            "status": "not_ready",
            "trade_date": today.isoformat(),
            "instrument_count": 0,
            "instruments": [],
            "websocket_instruments": [],
            "metadata": metadata,
        }

    xm_paths = getattr(service, "paths", {}) or {}
    supertrend_paths = getattr(service, "supertrend_paths", {}) or {}
    instruments: list[dict[str, Any]] = []
    for row in selected:
        key = str(row.get("instrument_key") or "")
        if not key:
            continue
        xm_document = _read_json(xm_paths.get(key))
        supertrend_document = _read_json(supertrend_paths.get(key))
        instrument_metadata = (
            (xm_document or {}).get("instrument")
            or {
                "instrument_key": key,
                "trading_symbol": row.get("trading_symbol"),
                "underlying_symbol": row.get("underlying_symbol"),
                "strike_price": row.get("strike_price"),
                "instrument_type": row.get("instrument_type"),
                "expiry": row.get("expiry_date") or row.get("expiry"),
                "lot_size": row.get("lot_size"),
                "tick_size": row.get("tick_size"),
            }
        )
        instruments.append({
            "instrument_key": key,
            "trading_symbol": row.get("trading_symbol") or instrument_metadata.get("trading_symbol"),
            "instrument": instrument_metadata,
            "xm_tradeedgepro": (xm_document or {}).get("xm_tradeedgepro"),
            "supertrend": (supertrend_document or {}).get("supertrend"),
            "snapshot_status": (
                "ready" if xm_document is not None and supertrend_document is not None
                else "partial"
            ),
        })

    ready_count = sum(item["snapshot_status"] == "ready" for item in instruments)
    websocket_instruments = [
        {
            "instrument_key": item["instrument_key"],
            "trading_symbol": item.get("trading_symbol") or "",
        }
        for item in instruments
        if item["snapshot_status"] == "ready"
    ]
    return {
        "status": metadata.get("status") or ("success" if ready_count == len(instruments) else "partial_success"),
        "trade_date": today.isoformat(),
        "expiry": (metadata.get("expiry") or {}).get("selected_nearest_expiry"),
        "instrument_count": len(instruments),
        "ready_count": ready_count,
        "failed_count": len(instruments) - ready_count,
        "metadata": metadata,
        "instruments": instruments,
        "websocket_instruments": websocket_instruments,
    }


def build_market_data_response(request: Request, index: str | None = None) -> dict[str, Any]:
    """Compose current index snapshots and NIFTY option-chain snapshots."""
    state = request.app.state
    instrument_store = getattr(state, "instrument_store", None)
    supertrend_service = getattr(state, "supertrend_feed_service", None)
    xm_service = getattr(state, "xm_tradeedgepro_service", None)
    option_chain_service = getattr(state, "nifty_option_chain_service", None)

    if supertrend_service is None or xm_service is None:
        raise HTTPException(status_code=503, detail="Indicator services are not available")

    if index:
        selected_key, selected_meta = _resolve_index(index)
        index_items = [(selected_key, selected_meta)]
    else:
        index_items = [(key, dict(meta)) for key, meta in INDEX_METADATA.items()]

    today = _today()
    output: list[dict[str, Any]] = []
    intervals = list(getattr(supertrend_service, "intervals", []) or ["1m"])

    for instrument_key, canonical_meta in index_items:
        catalog_meta = (
            instrument_store.get(instrument_key)
            if instrument_store is not None else None
        ) or {}
        instrument = {**canonical_meta, **catalog_meta, "instrument_key": instrument_key}

        supertrend_intervals: dict[str, Any] = {}
        for interval in intervals:
            snapshot = supertrend_service.snapshot(instrument_key, interval)
            if snapshot is not None:
                supertrend_intervals[interval] = snapshot

        xm_snapshot = xm_service.snapshot(instrument_key)
        canonical = str(canonical_meta.get("canonical") or "").upper()
        if canonical == "NIFTY" and option_chain_service is not None:
            option_chain = _option_chain_snapshot(option_chain_service, today)
        else:
            option_chain = {
                "status": "not_configured",
                "instrument_count": 0,
                "instruments": [],
                "message": (
                    "The current scheduled option-chain generator is configured "
                    "for NIFTY only."
                ),
            }

        output.append({
            "index": canonical,
            "instrument_key": instrument_key,
            "instrument": instrument,
            "supertrend": {
                "status": "ready" if supertrend_intervals else "not_ready",
                "intervals": supertrend_intervals,
            },
            "xm_tradeedgepro": xm_snapshot,
            "option_chain": option_chain,
        })

    # Expose only instruments whose current indicator state is available
    # for WebSocket delivery. Keep this catalog separate from full snapshots.
    websocket_instruments: list[dict[str, str]] = []
    seen_websocket_keys: set[str] = set()
    for item in output:
        index_key = item["instrument_key"]
        index_snapshot_ready = (
            bool(item["supertrend"]["intervals"])
            and item["xm_tradeedgepro"] is not None
        )
        if index_snapshot_ready and index_key not in seen_websocket_keys:
            websocket_instruments.append({
                "instrument_key": index_key,
                "trading_symbol": str(item["instrument"].get("trading_symbol") or ""),
            })
            seen_websocket_keys.add(index_key)
        for option in item["option_chain"].get("websocket_instruments", []):
            key = option["instrument_key"]
            if key not in seen_websocket_keys:
                websocket_instruments.append({
                    "instrument_key": key,
                    "trading_symbol": option.get("trading_symbol") or "",
                })
                seen_websocket_keys.add(key)

    option_count = sum(
        item["option_chain"].get("instrument_count", 0) for item in output
    )
    return {
        "success": True,
        "generated_at": datetime.now(ZoneInfo(settings.market_timezone)).isoformat(),
        "data_scope": "today_only",
        "summary": {
            "index_count": len(output),
            "option_chain_instrument_count": option_count,
            "option_chain_underlyings": [
                item["index"] for item in output
                if item["option_chain"].get("instrument_count", 0)
            ],
        },
        "indexes": output,
        "websocket_instruments": websocket_instruments,
    }


@router.get("/websocket-instruments")
def market_data_websocket_instruments(request: Request) -> dict[str, Any]:
    """Return only today's instruments with ready indicator WebSocket snapshots."""
    response = build_market_data_response(request)
    instruments = response.get("websocket_instruments", [])
    return {
        "success": True,
        "generated_at": response["generated_at"],
        "instrument_count": len(instruments),
        "instruments": instruments,
    }


@router.get("/latest")
def market_data_latest(
    request: Request,
    index: str | None = Query(
        default=None,
        description="Optional index filter: NIFTY, BANKNIFTY, MIDCPNIFTY or SENSEX.",
    ),
) -> dict[str, Any]:
    """Return all available index indicator snapshots and NIFTY option instruments."""
    return build_market_data_response(request, index=index)
