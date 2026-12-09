# routes/page_routes.py
"""HTML page routes.

Serves the Jinja2-rendered pages that make up the UI:

    GET /                     -> index.html (multi-index dashboard)
    GET /charts               -> instrument_list.html (Upstox search)
    GET /chart/{instrument_key}
                              -> chart.html (candles + EMA + OR levels)
    GET /isolated             -> isolated_instrument.html (level-isolation page)
    GET /positions            -> positions.html (position dashboard)
    GET /favicon.ico          -> 204 No Content

The templates live at <project_root>/templates/. If your project uses a
different location, change the single ``_TEMPLATES_DIR`` line below.

Chart data is fetched directly from Upstox by the browser (via the
``/api/upstox/*`` proxy), so the chart route only needs to pass the
instrument metadata + the side-panel instrument list to the template.

The positions page is a pure shell: every action (list / lock /
unlock / clear / exit) is served by the sibling JSON router
``upstox_app/apis/position_routes.py`` mounted at ``/api/positions``
in ``main.py``. The template's JS talks to that API directly, so this
route does no broker or Mongo work — it just renders the HTML shell.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from core.auth import is_authenticated

from services.instrument_registry import instrument_registry
from core import config
from routes.upstox_routes import lookup_instrument

logger = logging.getLogger(__name__)

router = APIRouter(tags=["pages"])

# ---------------------------------------------------------------------------
# Template discovery
# ---------------------------------------------------------------------------

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_TEMPLATES_DIR = _PROJECT_ROOT / "templates"

templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _resolve_underlying_name(entry: dict[str, Any]) -> str:
    return str(entry.get("underlying") or "").strip() or "—"


def _build_instrument_context(instrument_key: str) -> dict[str, Any]:
    """Return the ``instrument`` dict the chart template expects."""
    entry = instrument_registry.get(instrument_key)

    # A chart URL may be opened directly, after a process restart, or on a
    # different Railway worker than the one that handled search. In those
    # cases the in-memory search registration is unavailable. Resolve the
    # exact key from Upstox before rendering so the first HTML response has
    # the human trading symbol and option metadata.
    suffix = instrument_key.split("|", 1)[-1].strip()
    current_symbol = str((entry or {}).get("trading_symbol") or "").strip()
    needs_lookup = (
        entry is None
        or not current_symbol
        or current_symbol.isdigit()
        or current_symbol == suffix
    )
    if needs_lookup:
        try:
            lookup = lookup_instrument(instrument_key)
            if lookup.get("status") == "success" and isinstance(lookup.get("data"), dict):
                entry = instrument_registry.get(instrument_key)
        except Exception:
            logger.exception(
                "Chart metadata lookup failed for %s; rendering key fallback",
                instrument_key,
            )
    if entry is None:
        return {
            "instrument_key": instrument_key,
            "trading_symbol": instrument_key,
            "instrument_type": "",
            "option_type": "",
            "strike_price": None,
            "expiry": None,
            "underlying_symbol": None,
            "underlying": None,
            "exchange": "NSE" if "|" not in instrument_key else instrument_key.split("|", 1)[0],
            "segment": None,
            "lot_size": None,
            "tick_size": None,
            "name": None,
        }

    strike_type = (entry.get("strike_type") or "").upper()
    is_index = bool(entry.get("is_index"))

    return {
        "instrument_key": entry.get("instrument_key"),
        "trading_symbol": entry.get("trading_symbol") or instrument_key,
        "instrument_type": strike_type,
        "option_type": strike_type,
        "strike_price": entry.get("strike_price"),
        "expiry": entry.get("expiry"),
        "underlying_symbol": _resolve_underlying_name(entry),
        "underlying": _resolve_underlying_name(entry),
        "exchange": entry.get("exchange") or "NSE",
        "segment": entry.get("segment") or ("NSE_INDEX" if is_index else "NSE_FO"),
        "lot_size": entry.get("lot_size"),
        "tick_size": entry.get("tick_size"),
        "name": entry.get("trading_symbol"),
    }


def _build_side_panel_instruments() -> list[dict[str, Any]]:
    """Return the flat list the chart side panel renders as option cards."""
    out: list[dict[str, Any]] = []
    for e in instrument_registry.all():
        if e.get("is_index"):
            continue
        strike_type = (e.get("strike_type") or "").upper()
        if strike_type not in ("CE", "PE"):
            continue
        out.append({
            "instrument_key": e.get("instrument_key"),
            "option_type": strike_type,
            "strike_price": e.get("strike_price"),
            "expiry": e.get("expiry"),
        })
    return out


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    """Silence favicon 404s without shipping an asset."""
    return Response(status_code=204)

@router.get("/market-session")
def market_session_status() -> dict[str, Any]:
    """Expose only non-sensitive market hours and current session status."""
    return config.market_session_status()


@router.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    """Multi-index dashboard."""
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"app_name": "NG7"},
    )


@router.get("/charts", response_class=HTMLResponse)
def charts_page(request: Request) -> HTMLResponse:
    """Instrument search page."""
    return templates.TemplateResponse(
        request=request,
        name="instrument_list.html",
        context={
            "page_title": "Instrument Search",
            "instruments": [],
            "app_name": "NG7",
        },
    )



def _market_schedule_for_instrument(instrument_key: str) -> dict[str, Any]:
    """Return the exchange session profile used by this chart.

    Keep this registry keyed by exact instrument identifiers. Feed
    connectivity is intentionally handled separately by the chart socket.
    """
    normalized_key = str(instrument_key or "").strip().upper().replace("%7C", "|")

    if normalized_key in {
        "GLOBAL_INDEX|SGX NIFTY",
        "GLOBAL_INDEX|GIFT NIFTY",
    }:
        # NSE IX / GIFT Nifty regular sessions, effective 02-Nov-2026.
        # Session 2 ends at 02:45 IST on the following calendar day.
        holiday_dates = sorted({
            item.strip()
            for item in os.getenv("GIFT_NIFTY_HOLIDAYS", "").split(",")
            if item.strip()
        })
        return {
            "profile": "gift_nifty",
            "label": "GIFT Nifty",
            "timezone": "Asia/Kolkata",
            "weekdays": [1, 2, 3, 4, 5],
            "sessions": [
                {"name": "Session 1", "start": "05:15", "end": "15:40"},
                {"name": "Session 2", "start": "16:05", "end": "02:45"},
            ],
            "holidays": holiday_dates,
            "holiday_calendar_status": (
                "configured" if holiday_dates else "not_configured"
            ),
            "holiday_calendar_env": "GIFT_NIFTY_HOLIDAYS",
        }

    # Domestic chart and feed use the same environment-configured window.
    status = config.market_session_status()
    holidays = [status["date"]] if status.get("is_holiday") else []
    weekday_map = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}
    weekdays = sorted({
        weekday_map[item[:3].lower()]
        for item in config.MARKET_SESSION_DAYS
        if item[:3].lower() in weekday_map
    })
    return {
        "profile": "india_regular",
        "label": "India Market",
        "timezone": config.MARKET_TIMEZONE,
        "weekdays": weekdays or [1, 2, 3, 4, 5],
        "sessions": [
            {
                "name": "Regular Session",
                "start": config.MARKET_SESSION_START,
                "end": config.MARKET_SESSION_END,
            }
        ],
        "holidays": holidays,
        "holiday_calendar_status": "verified_today" if holidays else "server_gated",
    }


@router.get("/chart/{instrument_key:path}", response_class=HTMLResponse)
def chart_page(
    request: Request,
    instrument_key: str,
    symbol: str | None = None,          # ← NEW: optional ?symbol= override
) -> HTMLResponse:
    """Chart page."""
    instrument = _build_instrument_context(instrument_key)

    # Prefer the ?symbol= hint from the URL (e.g. when the enricher opens
    # /chart/NSE_FO%7C47855?symbol=NIFTY 25900 CE 01 DEC 26 from the
    # isolation dashboard). Fall back to the Upstox-resolved name, then
    # to the raw key.
    query_symbol = (symbol or "").strip()
    instrument_name = (
        query_symbol
        or instrument.get("trading_symbol")
        or instrument_key
    )

    return templates.TemplateResponse(
        request=request,
        name="chart.html",
        context={
            "app_name": "NG7",
            "is_guest": not bool(getattr(request.state, "member", None)) and not is_authenticated(request),
            "instrument_key": instrument_key,
            "instrument_name": instrument_name,
            "instrument": instrument,
            "market_schedule": _market_schedule_for_instrument(instrument_key),
            "instruments": _build_side_panel_instruments(),
            "total_candles": 0,
            "sr_left_bars": config.LIVE_SR_LEFT_BARS,
            "sr_right_bars": config.LIVE_SR_RIGHT_BARS,
        },
    )

@router.get("/isolated", response_class=HTMLResponse)
def isolated_page(request: Request) -> HTMLResponse:
    """Read-only daily performance dashboard.

    The page no longer reads or renders this process's local isolation
    engine state. Its browser reads today's upstream MongoDB snapshot
    through /live/performance/today-snapshot and uses the live index
    feed only while today's document has not yet been published.
    """
    return templates.TemplateResponse(
        request=request,
        name="isolated_instrument.html",
        context={
            "app_name": "NG7",
            "is_member": bool(getattr(request.state, "member", None)),
        },
    )

@router.get("/positions", response_class=HTMLResponse)
def positions_page(request: Request) -> HTMLResponse:
    """Read-only orders workspace backed by the upstream daily snapshots."""
    return templates.TemplateResponse(
        request=request,
        name="positions.html",
        context={
            "app_name": "NG7",
            "is_member": bool(getattr(request.state, "member", None)),
        },
    )