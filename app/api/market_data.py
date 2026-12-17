"""WebSocket-ready instrument catalog endpoint."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request

from app.config import INDEX_METADATA, settings

router = APIRouter(prefix="/api/v1/market-data", tags=["market-data"])

_INDEX_ALIASES = {
    str(meta.get("canonical") or "").upper(): (key, meta)
    for key, meta in INDEX_METADATA.items()
}
_INDEX_ALIASES.update({key.upper(): (key, meta) for key, meta in INDEX_METADATA.items()})


def _resolve_index(raw: str) -> tuple[str, dict[str, Any]]:
    normalized = " ".join((raw or "").strip().upper().replace("_", " ").split())
    normalized = normalized.replace(" ", "") if normalized in {"NIFTY 50", "NIFTY BANK"} else normalized
    aliases = {
        "NIFTY50": "NIFTY",
        "NIFTYBANK": "BANKNIFTY",
        "NIFTYMIDSELECT": "MIDCPNIFTY",
    }
    normalized = aliases.get(normalized, normalized)
    match = _INDEX_ALIASES.get(normalized)
    if match is None:
        supported = ", ".join(sorted(meta["canonical"] for meta in INDEX_METADATA.values()))
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported index {raw!r}. Supported indexes: {supported}",
        )
    key, metadata = match
    return key, dict(metadata)


def _index_instrument(key: str, metadata: dict[str, Any]) -> dict[str, str]:
    """Return the configured main-index descriptor independent of feed readiness."""
    return {
        "instrument_key": key,
        "trading_symbol": str(metadata.get("trading_symbol") or ""),
    }


def _option_instruments(request: Request, canonical_index: str) -> list[dict[str, str]]:
    # The currently scheduled persisted option-chain generator manages NIFTY.
    if canonical_index != "NIFTY":
        return []

    service = getattr(request.app.state, "nifty_option_chain_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Option-chain service is not available")

    today = datetime.now(ZoneInfo(settings.market_timezone)).date()
    if getattr(service, "active_date", None) != today:
        return []

    xm_paths = getattr(service, "paths", {}) or {}
    supertrend_paths = getattr(service, "supertrend_paths", {}) or {}
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in getattr(service, "selected", []) or []:
        key = str(row.get("instrument_key") or "").strip()
        symbol = str(row.get("trading_symbol") or "").strip()
        if not key or not symbol or key in seen:
            continue
        xm_path = xm_paths.get(key)
        supertrend_path = supertrend_paths.get(key)
        if not xm_path or not supertrend_path:
            continue
        try:
            xm_file = Path(xm_path)
            supertrend_file = Path(supertrend_path)
            if not xm_file.is_file() or not supertrend_file.is_file():
                continue
            xm_payload = json.loads(xm_file.read_text(encoding="utf-8"))
            supertrend_payload = json.loads(supertrend_file.read_text(encoding="utf-8"))
            if not isinstance(xm_payload, dict) or not isinstance(supertrend_payload, dict):
                continue
            if not isinstance(xm_payload.get("xm_tradeedgepro"), dict):
                continue
            if not isinstance(supertrend_payload.get("supertrend"), dict):
                continue
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
        result.append({"instrument_key": key, "trading_symbol": symbol})
        seen.add(key)
    return result


@router.get("/websocket-instruments")
def market_data_websocket_instruments(
    request: Request,
    type: str = Query(..., alias="type", description="Instrument type: index or options."),
    index: str | None = None,
) -> dict[str, Any]:
    """Return WebSocket-ready descriptors for all indexes or one index's options."""
    instrument_type = type.strip().lower()
    if instrument_type not in {"index", "options"}:
        raise HTTPException(status_code=422, detail="type must be either 'index' or 'options'")

    if instrument_type == "index":
        selected_indexes = (
            [_resolve_index(index)] if index
            else [(key, dict(meta)) for key, meta in INDEX_METADATA.items()]
        )
        instruments: list[dict[str, str]] = []
        for key, metadata in selected_indexes:
            instruments.append(_index_instrument(key, metadata))
        canonical_index = metadata.get("canonical") if index else None
    else:
        if not index:
            raise HTTPException(
                status_code=422,
                detail="index is required when type='options'",
            )
        _key, metadata = _resolve_index(index)
        canonical_index = str(metadata.get("canonical") or "").upper()
        instruments = _option_instruments(request, canonical_index)

    response = {
        "success": True,
        "status": "completed",
        "type": instrument_type,
        **({"index": canonical_index} if canonical_index else {}),
        "instrument_count": len(instruments),
        "instruments": instruments,
    }

    if instrument_type == "options":
        service = getattr(request.app.state, "nifty_option_chain_service", None)
        today = datetime.now(ZoneInfo(settings.market_timezone)).date()
        active_today = bool(service and getattr(service, "active_date", None) == today)
        expected_count = (
            len(getattr(service, "selected", []) or []) if active_today else 0
        )
        metadata = getattr(service, "metadata", {}) or {} if service else {}
        last_run = getattr(service, "last_run", {}) or {} if service else {}
        # Never leak yesterday's completed status into today's new calculation window.
        metadata_is_today = str(metadata.get("trade_date") or "") == today.isoformat()
        run_is_today = str(last_run.get("trade_date") or "") == today.isoformat()
        raw_status = str(
            (metadata.get("status") if metadata_is_today else None)
            or (last_run.get("status") if run_is_today else None)
            or ""
        ).lower()
        summary = metadata.get("instrument_summary") or {}
        processed_count = int(summary.get("processed", len(instruments)) or 0)
        failed_count = int(summary.get("failed", 0) or 0)

        if raw_status == "processing":
            calculation_status = "in_progress"
            # Files are atomically published only after both indicator calculations succeed.
            processed_count = len(instruments)
        elif raw_status == "success":
            calculation_status = "completed"
        elif raw_status == "partial_success":
            calculation_status = "partial_success"
        elif raw_status == "failed":
            calculation_status = "failed"
        elif raw_status in {"pending", "not_started", "outside_market_session", "not_active", ""}:
            calculation_status = (
                "completed" if expected_count and len(instruments) == expected_count
                else "in_progress" if expected_count
                else "pending"
            )
        else:
            calculation_status = "in_progress" if expected_count else "pending"

        response.update({
            "status": calculation_status,
            "instrument_count": expected_count,
            "processed_count": processed_count,
            "failed_count": failed_count,
        })

    return response
