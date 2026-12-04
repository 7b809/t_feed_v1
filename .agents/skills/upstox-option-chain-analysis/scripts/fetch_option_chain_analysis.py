# .agents/skills/upstox-option-chain-analysis/scripts/fetch_option_chain_analysis.py
"""Read-only Upstox index option-chain fetcher and analysis engine."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

import requests

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from algoai.cli.spot_validation import validate_spot_data

UPSTOX_OPTION_CHAIN_URL = "https://api.upstox.com/v2/option/chain"
UPSTOX_MARKET_QUOTE_URL = "https://api.upstox.com/v2/market-quote/quotes"
# Live option contracts endpoint — the authoritative source for future expiries.
UPSTOX_OPTION_CONTRACTS_URL = "https://api.upstox.com/v2/option/contract"
API_TIMEOUT_SECONDS = 15

INDEX_CONFIG: dict[str, dict[str, Any]] = {
    "NIFTY": {"instrument_key": "NSE_INDEX|Nifty 50", "lot_size": 65, "step": 50},
    "BANKNIFTY": {"instrument_key": "NSE_INDEX|Nifty Bank", "lot_size": 30, "step": 100},
    "MIDCPNIFTY": {"instrument_key": "NSE_INDEX|NIFTY MID SELECT", "lot_size": 75, "step": 25},
    "SENSEX": {"instrument_key": "BSE_INDEX|SENSEX", "lot_size": 20, "step": 100},
}

# Relative aliases resolved against the live contracts list.
RELATIVE_EXPIRY_ALIASES: dict[str, tuple[str, int]] = {
    "nearest": ("weekly", 0),
    "current_week": ("weekly", 0),
    "next_week": ("weekly", 1),
    "far_week": ("weekly", 2),
    "current_month": ("monthly", 0),
    "next_month": ("monthly", 1),
    "far_month": ("monthly", 2),
}


def _number(value: Any) -> float | None:
    """Convert finite numeric input; reject booleans, nulls, NaN and infinities."""
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _round(value: float | None, digits: int = 2) -> float | None:
    return round(value, digits) if value is not None else None


def format_indian_oi(value: float | int | None) -> str | None:
    """Format OI into Cr/L; preserve unavailable values as null."""
    num = _number(value)
    if num is None:
        return None
    sign = "-" if num < 0 else ""
    absolute = abs(num)
    if absolute >= 10_000_000:
        return f"{sign}{absolute / 10_000_000:.2f} Cr"
    if absolute >= 100_000:
        return f"{sign}{absolute / 100_000:.2f} L"
    return f"{sign}{int(absolute):,}"


def classify_buildup(oi_chg: float | None, ltp_chg: float | None) -> str:
    """Classify only when both OI and option-price changes are observable."""
    if oi_chg is None or ltp_chg is None:
        return "Insufficient Data"
    if oi_chg > 0 and ltp_chg < 0:
        return "Short Buildup"
    if oi_chg > 0 and ltp_chg > 0:
        return "Long Buildup"
    if oi_chg < 0 and ltp_chg > 0:
        return "Short Covering"
    if oi_chg < 0 and ltp_chg < 0:
        return "Long Unwinding"
    return "Neutral / Flat"


def _fresh_positioning_note(
    side: str, strike: float, oi_change: float | None, ltp_change: float | None
) -> str | None:
    """Describe heavy fresh OI addition only when price confirms its classification."""
    if oi_change is None or oi_change <= 0:
        return None

    classification = classify_buildup(oi_change, ltp_change)
    if side == "CE":
        if classification == "Short Buildup":
            return (
                f"Heavy fresh Call writing at {strike:.0f} CE; "
                "this may indicate potential resistance, subject to spot confirmation."
            )
        if classification == "Long Buildup":
            return (
                f"Heavy fresh Call buying at {strike:.0f} CE; "
                "this indicates bullish option-premium participation, not guaranteed underlying follow-through."
            )
    elif side == "PE":
        if classification == "Short Buildup":
            return (
                f"Heavy fresh Put writing at {strike:.0f} PE; "
                "this may indicate potential support, subject to spot confirmation."
            )
        if classification == "Long Buildup":
            return (
                f"Heavy fresh Put buying at {strike:.0f} PE; "
                "this indicates bearish option-premium participation, not guaranteed underlying follow-through."
            )
    return None


def resolve_token() -> str | None:
    """
    Resolve the production Upstox token using the same MongoDB-backed provider
    used by the AlgoAI launcher.
    """
    token = os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
    if token:
        return token

    try:
        from algoai.core.token_manager import load_access_token
    except Exception as exc:
        raise RuntimeError(
            "Could not import the repository Upstox token manager. "
            "Run this script from a complete AlgoAI repository checkout."
        ) from exc

    env_file = REPO_ROOT / ".env"
    try:
        token = load_access_token(env_file)
    except Exception as exc:
        raise RuntimeError(
            "MongoDB-backed Upstox token lookup failed. Verify MONGO_URL, "
            "MongoDB connectivity, and UPSTOX_APP_V2.app_tokens document "
            "with _id='upstox_access_token'."
        ) from exc

    if not isinstance(token, str) or not token.strip():
        raise RuntimeError(
            "MongoDB token manager returned an empty Upstox access token."
        )
    return token.strip()


def _decode_json_response(body: bytes, context: str) -> dict[str, Any]:
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{context}: Upstox returned a non-JSON response.") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"{context}: Upstox returned an unexpected response shape.")
    return payload


def _upstox_get(url: str, params: dict[str, str], token: str) -> dict[str, Any]:
    """Single authenticated GET via requests. No blind retries, especially for terminal 403s."""
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }
    try:
        response = requests.get(
            url,
            params=params,
            headers=headers,
            timeout=API_TIMEOUT_SECONDS,
        )
    except requests.exceptions.Timeout as exc:
        raise RuntimeError(
            f"Upstox request timed out after {API_TIMEOUT_SECONDS}s."
        ) from exc
    except requests.exceptions.ConnectionError as exc:
        raise RuntimeError(f"Upstox network error: {exc}") from exc
    except requests.exceptions.RequestException as exc:
        raise RuntimeError(f"Upstox request failed: {exc}") from exc

    if response.status_code >= 400:
        body = response.text or ""
        try:
            detail = response.json()
        except ValueError:
            detail = {}
        if not isinstance(detail, dict):
            detail = {}
        if response.status_code == 403 and (
            detail.get("error_code") == 1010
            or detail.get("error_name") == "browser_signature_banned"
        ):
            ray_id = detail.get("ray_id")
            timestamp = detail.get("timestamp")
            raise RuntimeError(
                "UPSTOX_ACCESS_BLOCKED: Cloudflare Error 1010 (HTTP 403). "
                "The API owner has blocked this client signature. Do not retry or "
                "rotate identities; contact Upstox API support with "
                f"ray_id={ray_id or 'not supplied'}, timestamp={timestamp or 'not supplied'}. "
                "No option-chain data was received."
            )
        message = detail.get("message") or detail.get("errors") or body[:1000]
        raise RuntimeError(f"Upstox HTTP {response.status_code}: {message}")

    return _decode_json_response(response.content, "API response")


# ---------------------------------------------------------------------------
# Expiry resolution (live /option/contract endpoint)
# ---------------------------------------------------------------------------

def fetch_live_expiries(instrument_key: str, token: str) -> list[str]:
    """
    Fetch the authoritative list of live (future + current) expiries from
    GET /v2/option/contract.

    The response is a list of contract objects, each carrying an `expiry`
    field in YYYY-MM-DD format[citation:1][citation:4]. We extract, dedupe,
    sort, and return the unique expiry dates.
    """
    payload = _upstox_get(
        UPSTOX_OPTION_CONTRACTS_URL,
        {"instrument_key": instrument_key},
        token,
    )
    if payload.get("status") not in (None, "success"):
        raise RuntimeError(
            f"Upstox option-contracts API returned status={payload.get('status')!r}."
        )
    data = payload.get("data")
    if not isinstance(data, list) or not data:
        raise RuntimeError(
            f"Upstox option-contracts API returned no contracts for {instrument_key}."
        )

    seen: set[str] = set()
    expiries: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        raw = item.get("expiry")
        if not isinstance(raw, str):
            continue
        try:
            parsed = dt.date.fromisoformat(raw.strip())
        except ValueError:
            continue
        iso = parsed.isoformat()
        if iso not in seen:
            seen.add(iso)
            expiries.append(iso)
    if not expiries:
        raise RuntimeError(
            f"Option-contracts response contained no valid expiry dates for {instrument_key}."
        )
    expiries.sort()
    return expiries


def _filter_future_weekly(expiries: list[str], today: dt.date) -> list[str]:
    """Return weekly-bucket expiries: today-or-later, ascending."""
    return [iso for iso in expiries if dt.date.fromisoformat(iso) >= today]


def _filter_future_monthly(expiries: list[str], today: dt.date) -> list[str]:
    """Return monthly-bucket expiries: the last expiry of each month >= today."""
    by_month: dict[tuple[int, int], str] = {}
    for iso in expiries:
        d = dt.date.fromisoformat(iso)
        if d < today:
            continue
        key = (d.year, d.month)
        if key not in by_month or iso > by_month[key]:
            by_month[key] = iso
    return [by_month[key] for key in sorted(by_month)]


def resolve_expiry(
    expiry: str, instrument_key: str, token: str
) -> tuple[str, list[str]]:
    """
    Resolve the user-supplied expiry argument to a concrete YYYY-MM-DD date
    using the live option-contracts endpoint.

    Returns (resolved_iso_date, all_live_expiries).

    Behavior:
      - Explicit YYYY-MM-DD: validated and returned as-is.
      - Relative alias: resolved against the live contracts list. If the
        contracts API is unavailable, the alias is passed through verbatim
        (Upstox's /option/chain supports these keywords directly[citation:6]),
        with an empty `all_live_expiries` list.
    """
    value = expiry.strip()
    if not value:
        raise ValueError("Expiry must not be empty.")

    lowered = value.lower()
    if lowered not in RELATIVE_EXPIRY_ALIASES:
        try:
            dt.date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(
                "Expiry must be YYYY-MM-DD or one of: nearest, current_week, "
                "next_week, far_week, current_month, next_month, far_month."
            ) from exc
        # Explicit date: best-effort fetch of live list for annotation only.
        try:
            all_live = fetch_live_expiries(instrument_key, token)
        except RuntimeError:
            all_live = []
        return value, all_live

    # Relative alias path.
    try:
        all_live = fetch_live_expiries(instrument_key, token)
    except RuntimeError as exc:
        # Fallback: pass the alias straight to /option/chain.
        # Upstox officially supports relative keywords on that endpoint.
        # We surface the contracts-fetch failure as a non-fatal warning via
        # the empty list; the chain call will either succeed (Upstox resolves
        # the keyword) or fail with a clear upstream error.
        _ = exc  # swallow details; caller sees empty annotation list
        return lowered, []

    today = dt.date.today()
    bucket, index = RELATIVE_EXPIRY_ALIASES[lowered]

    if bucket == "weekly":
        candidates = _filter_future_weekly(all_live, today)
        bucket_label = "weekly"
    else:
        candidates = _filter_future_monthly(all_live, today)
        bucket_label = "monthly"

    if not candidates:
        raise RuntimeError(
            f"No {bucket_label} expiries available on/after {today.isoformat()} "
            f"for {instrument_key}. Live contracts returned: {all_live}."
        )
    if index >= len(candidates):
        raise RuntimeError(
            f"Expiry alias {lowered!r} requested {bucket_label}[{index}] but only "
            f"{len(candidates)} are available on/after {today.isoformat()}: "
            f"{candidates}. Use an explicit YYYY-MM-DD instead."
        )
    return candidates[index], all_live


def _option_side(item: dict[str, Any], side: str) -> dict[str, Any]:
    option = item.get(side) or {}
    if not isinstance(option, dict):
        option = {}
    market = option.get("market_data") or {}
    greeks = option.get("option_greeks") or {}
    if not isinstance(market, dict):
        market = {}
    if not isinstance(greeks, dict):
        greeks = {}

    oi = _number(market.get("oi"))
    previous_oi = _number(market.get("prev_oi"))
    ltp = _number(market.get("ltp"))
    close = _number(market.get("close_price"))
    return {
        "oi": oi,
        "oi_chg": oi - previous_oi if oi is not None and previous_oi is not None else None,
        "ltp": ltp,
        "ltp_chg": ltp - close if ltp is not None and close is not None else None,
        "volume": _number(market.get("volume")),
        "iv": _number(greeks.get("iv")),
        "delta": _number(greeks.get("delta")),
        "gamma": _number(greeks.get("gamma")),
        "theta": _number(greeks.get("theta")),
        "vega": _number(greeks.get("vega")),
        "oi_change_available": oi is not None and previous_oi is not None,
        "price_change_available": ltp is not None and close is not None,
    }


def normalize_chain_rows(raw_items: list[Any]) -> tuple[float, str, list[dict[str, Any]], list[str]]:
    """Normalize Upstox chain records while retaining partial/missing-side data."""
    spot: float | None = None
    resolved_expiry = ""
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    skipped = 0

    for item in raw_items:
        if not isinstance(item, dict):
            skipped += 1
            continue
        strike = _number(item.get("strike_price"))
        if strike is None or strike <= 0:
            skipped += 1
            continue
        item_spot = _number(item.get("underlying_spot_price"))
        if spot is None and item_spot is not None and item_spot > 0:
            spot = item_spot
        if not resolved_expiry and item.get("expiry"):
            resolved_expiry = str(item["expiry"])
        call = _option_side(item, "call_options")
        put = _option_side(item, "put_options")
        row = {"strike": strike}
        for prefix, side in (("ce", call), ("pe", put)):
            for field in ("oi", "oi_chg", "ltp", "ltp_chg", "volume", "iv", "delta", "gamma", "theta", "vega"):
                row[f"{prefix}_{field}"] = side[field]
            row[f"{prefix}_oi_display"] = format_indian_oi(side["oi"])
            row[f"{prefix}_oi_chg_display"] = format_indian_oi(side["oi_chg"])
            row[f"{prefix}_buildup"] = classify_buildup(side["oi_chg"], side["ltp_chg"])
        rows.append(row)

    if skipped:
        warnings.append(f"Skipped {skipped} malformed chain record(s).")
    if not rows:
        raise RuntimeError("Upstox returned no valid strike records in the option chain.")
    if spot is None:
        raise RuntimeError("Option-chain response did not contain a valid underlying_spot_price.")
    rows.sort(key=lambda row: row["strike"])
    return spot, resolved_expiry, rows, warnings


def fetch_live_upstox_chain(
    index_name: str, expiry: str, token: str
) -> tuple[float, str, list[dict[str, Any]], dict[str, Any]]:
    """Fetch option chain and best-effort underlying session quote."""
    index = index_name.upper()
    if index not in INDEX_CONFIG:
        raise ValueError(f"Unsupported index: {index_name}")
    cfg = INDEX_CONFIG[index]

    expiry_param, all_live_expiries = resolve_expiry(
        expiry, cfg["instrument_key"], token
    )

    chain_response = _upstox_get(
        UPSTOX_OPTION_CHAIN_URL,
        {"instrument_key": cfg["instrument_key"], "expiry_date": expiry_param},
        token,
    )
    if chain_response.get("status") not in (None, "success"):
        raise RuntimeError(f"Upstox option-chain API returned status={chain_response.get('status')!r}.")
    raw_items = chain_response.get("data")
    if not isinstance(raw_items, list) or not raw_items:
        raise RuntimeError(
            f"Empty option chain for {index} (expiry={expiry_param}). "
            "The selected expiry may not be available or the market data may be unavailable."
        )
    spot, resolved_expiry, rows, warnings = normalize_chain_rows(raw_items)
    resolved_expiry = resolved_expiry or expiry_param

    session: dict[str, Any] = {
        "open": None, "high": None, "low": None, "prev_close": None,
        "change": None, "change_pct": None, "days_to_expiry": None,
        "requested_expiry": expiry,
        "resolved_expiry": resolved_expiry,
        "live_expiries": all_live_expiries,
        "warnings": warnings,
    }
    try:
        quote = _upstox_get(
            UPSTOX_MARKET_QUOTE_URL,
            {"instrument_key": cfg["instrument_key"]},
            token,
        )
        quote_data = quote.get("data") or {}
        quote_item = next(iter(quote_data.values()), {}) if isinstance(quote_data, dict) else {}
        ohlc = quote_item.get("ohlc") or {}
        quote_spot = _number(quote_item.get("last_price"))
        if quote_spot and spot <= 0:
            spot = quote_spot
        previous_close = _number(ohlc.get("close"))
        change = _number(quote_item.get("net_change"))
        if change is None and spot is not None and previous_close is not None:
            change = spot - previous_close
        session.update({
            "open": _number(ohlc.get("open")),
            "high": _number(ohlc.get("high")),
            "low": _number(ohlc.get("low")),
            "prev_close": previous_close,
            "change": _round(change),
            "change_pct": _round(change / previous_close * 100) if change is not None and previous_close else None,
        })
    except Exception as exc:
        session["warnings"].append(f"Underlying quote unavailable: {exc}")

    try:
        expiry_date = dt.date.fromisoformat(resolved_expiry)
        session["days_to_expiry"] = max((expiry_date - dt.date.today()).days, 0)
    except ValueError:
        pass

    # Independent V3 quote validation is best-effort: preserve the option-chain
    # result, but expose any missing or inconsistent reference data explicitly.
    session["spot_validation"] = validate_spot_data(
        cfg["instrument_key"], spot, session, token
    )
    session["warnings"].extend(session["spot_validation"].get("warnings", []))

    return spot, resolved_expiry, rows, session


def _sum_complete(rows: list[dict[str, Any]], key: str) -> float | None:
    """Return an aggregate only when every strike has that field."""
    values = [row.get(key) for row in rows]
    if not values or any(value is None for value in values):
        return None
    return sum(values)


def _weighted_average(rows: list[dict[str, Any]], key: str, weight_key: str) -> float | None:
    values = [(row.get(key), row.get(weight_key, 0) or 0) for row in rows]
    usable = [(value, weight) for value, weight in values if value is not None and weight > 0]
    if not usable:
        return None
    total_weight = sum(weight for _, weight in usable)
    return round(sum(value * weight for value, weight in usable) / total_weight, 2)


def analyze_rows(
    index_name: str,
    expiry: str,
    spot_ltp: float,
    rows: list[dict[str, Any]],
    *,
    window: int = 12,
    atm_iv: float | None = None,
    overall_pcr: float | None = None,
    session_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Produce an auditable snapshot; aggregate metrics use the full chain."""
    spot = _number(spot_ltp)
    if window < 1:
        raise ValueError("window must be >= 1")
    if spot is None or spot <= 0:
        raise ValueError("spot_ltp must be a finite number greater than zero")
    if not isinstance(rows, list):
        raise ValueError("rows must be a list of normalized strike records")
    cfg = INDEX_CONFIG.get(index_name.upper(), INDEX_CONFIG["NIFTY"])
    step = float(cfg["step"])
    meta = session_meta or {}
    valid_rows = [
        row for row in rows
        if isinstance(row, dict) and _number(row.get("strike")) is not None
    ]
    if not valid_rows:
        raise ValueError("Option chain contains no valid strike rows.")
    valid_rows.sort(key=lambda row: float(row["strike"]))

    total_call_oi = _sum_complete(valid_rows, "ce_oi")
    total_put_oi = _sum_complete(valid_rows, "pe_oi")
    total_call_volume = _sum_complete(valid_rows, "ce_volume")
    total_put_volume = _sum_complete(valid_rows, "pe_volume")
    total_call_oi_change = _sum_complete(valid_rows, "ce_oi_chg")
    total_put_oi_change = _sum_complete(valid_rows, "pe_oi_chg")
    if overall_pcr is None:
        overall_pcr = (
            round(total_put_oi / total_call_oi, 3)
            if total_call_oi is not None and total_call_oi > 0 and total_put_oi is not None
            else None
        )

    atm_grid = math.floor((spot / step) + 0.5) * step
    atm_row = min(valid_rows, key=lambda row: abs(float(row["strike"]) - atm_grid))
    atm_strike = float(atm_row["strike"])
    filtered = [
        row for row in valid_rows
        if abs(float(row["strike"]) - atm_strike) <= window * step
    ]
    resistance = [row for row in filtered if float(row["strike"]) >= spot]
    support = [row for row in filtered if float(row["strike"]) <= spot]
    top_res = sorted(
        resistance,
        key=lambda row: (row.get("ce_oi") or 0, row.get("ce_oi_chg") or 0),
        reverse=True,
    )[:4]
    top_sup = sorted(
        support,
        key=lambda row: (row.get("pe_oi") or 0, row.get("pe_oi_chg") or 0),
        reverse=True,
    )[:4]

    def level(row: dict[str, Any], side: str) -> dict[str, Any]:
        oi = row.get(f"{side}_oi")
        oi_change = row.get(f"{side}_oi_chg")
        return {
            "strike": float(row["strike"]),
            f"{side}_oi": oi,
            f"{side}_oi_display": format_indian_oi(oi),
            f"{side}_oi_chg": oi_change,
            f"{side}_oi_chg_display": format_indian_oi(oi_change),
            f"{side}_ltp": row.get(f"{side}_ltp"),
            f"{side}_iv": row.get(f"{side}_iv"),
            f"{side}_delta": row.get(f"{side}_delta"),
            "strike_pcr": round((row.get("pe_oi") or 0) / row["ce_oi"], 3)
            if row.get("ce_oi") and row.get("pe_oi") is not None else None,
        }

    atm_call = _number(atm_row.get("ce_ltp"))
    atm_put = _number(atm_row.get("pe_ltp"))
    straddle = round(atm_call + atm_put, 2) if atm_call is not None and atm_put is not None else None
    implied_range = (
        [round(atm_strike - straddle, 2), round(atm_strike + straddle, 2)]
        if straddle is not None else None
    )
    iv_values = [
        value for value in (_number(atm_row.get("ce_iv")), _number(atm_row.get("pe_iv")))
        if value is not None
    ]
    if atm_iv is None and iv_values:
        atm_iv = round(sum(iv_values) / len(iv_values), 2)

    atm_band = [row for row in filtered if abs(float(row["strike"]) - atm_strike) <= 4 * step]
    buildup_summary = []
    squeeze_notes: list[str] = []
    for row in atm_band:
        ce_change = row.get("ce_oi_chg")
        pe_change = row.get("pe_oi_chg")
        buildup_summary.append({
            "strike": float(row["strike"]),
            "ce_buildup": classify_buildup(ce_change, row.get("ce_ltp_chg")),
            "pe_buildup": classify_buildup(pe_change, row.get("pe_ltp_chg")),
            "ce_ltp": row.get("ce_ltp"),
            "pe_ltp": row.get("pe_ltp"),
            "ce_oi": row.get("ce_oi"),
            "pe_oi": row.get("pe_oi"),
            "ce_oi_display": format_indian_oi(row.get("ce_oi")),
            "pe_oi_display": format_indian_oi(row.get("pe_oi")),
            "ce_oi_chg": ce_change,
            "pe_oi_chg": pe_change,
            "ce_oi_chg_display": format_indian_oi(ce_change),
            "pe_oi_chg_display": format_indian_oi(pe_change),
        })
        strike = float(row["strike"])
        if abs(strike - spot) <= step:
            ce_oi = _number(row.get("ce_oi"))
            if ce_oi is not None and ce_oi > 0 and ce_change is not None and ce_change / ce_oi >= 0.40:
                note = _fresh_positioning_note("CE", strike, ce_change, row.get("ce_ltp_chg"))
                if note:
                    squeeze_notes.append(note)

            pe_oi = _number(row.get("pe_oi"))
            if pe_oi is not None and pe_oi > 0 and pe_change is not None and pe_change / pe_oi >= 0.40:
                note = _fresh_positioning_note("PE", strike, pe_change, row.get("pe_ltp_chg"))
                if note:
                    squeeze_notes.append(note)

    nearest_res = min((float(row["strike"]) for row in resistance), default=atm_strike + step)
    nearest_sup = max((float(row["strike"]) for row in support), default=atm_strike - step)
    strongest_res = float(top_res[0]["strike"]) if top_res else nearest_res
    strongest_sup = float(top_sup[0]["strike"]) if top_sup else nearest_sup

    if overall_pcr is None:
        direction = "neutral"
        bias = "PCR unavailable; use spot acceptance and confirmed OI changes rather than inferring directional positioning."
    elif overall_pcr >= 1.15:
        direction = "bullish"
        bias = f"Put OI exceeds Call OI (PCR {overall_pcr:.2f}); positioning leans bullish, subject to price confirmation."
    elif overall_pcr <= 0.75:
        direction = "bearish"
        bias = f"Call OI dominates Put OI (PCR {overall_pcr:.2f}); positioning leans bearish/capped, subject to price confirmation."
    else:
        direction = "neutral"
        bias = f"Aggregate PCR {overall_pcr:.2f} is in the configured balanced zone; range-bound interpretation needs price confirmation."

    warnings = list(meta.get("warnings") or [])
    spot_validation = meta.get("spot_validation")
    if not isinstance(spot_validation, dict):
        spot_validation = {
            "status": "UNAVAILABLE", "validated": False,
            "instrument_key": cfg["instrument_key"],
            "sources": {}, "calculated": {}, "checks": {},
            "warnings": ["Independent Upstox V3 spot validation was not supplied."],
        }
    if spot_validation.get("validated") is not True:
        warnings.extend(str(item) for item in spot_validation.get("warnings", []))
    if any(row.get("ce_oi_chg") is None or row.get("pe_oi_chg") is None for row in valid_rows):
        warnings.append("Some prev_oi values are missing; OI-change totals and buildup labels may be incomplete.")
    if any(row.get("ce_ltp_chg") is None or row.get("pe_ltp_chg") is None for row in valid_rows):
        warnings.append("Some close_price values are missing; option-price changes and buildup labels may be incomplete.")
    if atm_call is None or atm_put is None:
        warnings.append("ATM straddle unavailable because one or both ATM option premiums are missing.")
    return {
        "read_only": True,
        "status": "ok",
        "index": index_name.upper(),
        "expiry": expiry,
        "resolved_expiry": meta.get("resolved_expiry", expiry),
        "days_to_expiry": meta.get("days_to_expiry"),
        "market_lot": int(cfg["lot_size"]),
        "spot": {
            "ltp": spot,
            "open": meta.get("open"),
            "high": meta.get("high"),
            "low": meta.get("low"),
            "prev_close": meta.get("prev_close"),
            "change": meta.get("change"),
            "change_pct": meta.get("change_pct"),
        },
        "metrics": {
            "atm_strike": atm_strike,
            "atm_call_ltp": atm_call,
            "atm_put_ltp": atm_put,
            "atm_iv": atm_iv,
            "pcr": overall_pcr,
            "implied_straddle_points": straddle,
            "implied_range": implied_range,
        },
        "option_totals": {
            "call_oi": total_call_oi,
            "put_oi": total_put_oi,
            "call_oi_change": total_call_oi_change,
            "put_oi_change": total_put_oi_change,
            "call_volume": total_call_volume,
            "put_volume": total_put_volume,
            "oi_change_coverage": {
                "call_rows": sum(row.get("ce_oi_chg") is not None for row in valid_rows),
                "put_rows": sum(row.get("pe_oi_chg") is not None for row in valid_rows),
                "total_rows": len(valid_rows),
            },
        },
        "levels": {
            "resistance_strikes": [level(row, "ce") for row in top_res],
            "support_strikes": [level(row, "pe") for row in top_sup],
        },
        "buildup_summary": buildup_summary,
        "greeks": {
            "atm_call": {key: atm_row.get(f"ce_{key}") for key in ("iv", "delta", "gamma", "theta", "vega")},
            "atm_put": {key: atm_row.get(f"pe_{key}") for key in ("iv", "delta", "gamma", "theta", "vega")},
            "near_atm_call_oi_weighted_iv": _weighted_average(atm_band, "ce_iv", "ce_oi"),
            "near_atm_put_oi_weighted_iv": _weighted_average(atm_band, "pe_iv", "pe_oi"),
        },
        "market_bias": {"direction": direction, "summary": bias},
        "triggers": {
            "upside_breakout": f"Watch for sustained spot acceptance above {strongest_res:.0f}; this is an observation level, not an automatic entry.",
            "downside_breakdown": f"Watch for sustained spot acceptance below {strongest_sup:.0f}; this is an observation level, not an automatic entry.",
            "squeeze_notes": squeeze_notes,
            "bias_summary": bias,
        },
        "spot_validation": spot_validation,
        "data_quality": {
            "valid_strike_count": len(valid_rows),
            "analyzed_strike_count": len(filtered),
            "warnings": list(dict.fromkeys(warnings)),
        },
        "error": None,
    }


def _error_payload(index_name: str, expiry: str, message: str) -> dict[str, Any]:
    cfg = INDEX_CONFIG.get(index_name.upper(), INDEX_CONFIG["NIFTY"])
    return {
        "read_only": True, "status": "error", "index": index_name.upper(),
        "expiry": expiry, "days_to_expiry": None, "market_lot": int(cfg["lot_size"]),
        "spot": {"ltp": 0.0, "open": None, "high": None, "low": None, "prev_close": None, "change": None, "change_pct": None},
        "metrics": {"atm_strike": 0.0, "atm_call_ltp": None, "atm_put_ltp": None, "atm_iv": None, "pcr": None, "implied_straddle_points": None, "implied_range": None},
        "option_totals": {"call_oi": None, "put_oi": None, "call_oi_change": None, "put_oi_change": None, "call_volume": None, "put_volume": None, "oi_change_coverage": {"call_rows": 0, "put_rows": 0, "total_rows": 0}},
        "levels": {"resistance_strikes": [], "support_strikes": []},
        "buildup_summary": [],
        "greeks": {"atm_call": {}, "atm_put": {}, "near_atm_call_oi_weighted_iv": None, "near_atm_put_oi_weighted_iv": None},
        "market_bias": {"direction": "unavailable", "summary": "Analysis failed; inspect error field."},
        "triggers": {"upside_breakout": "Unavailable.", "downside_breakdown": "Unavailable.", "squeeze_notes": [], "bias_summary": "Analysis failed; inspect error field."},
        "spot_validation": {
            "status": "UNAVAILABLE", "validated": False,
            "instrument_key": INDEX_CONFIG.get(index_name.upper(), INDEX_CONFIG["NIFTY"])["instrument_key"],
            "sources": {}, "calculated": {}, "checks": {},
            "warnings": ["Spot validation was skipped because option-chain fetching failed."],
        },
        "data_quality": {"valid_strike_count": 0, "analyzed_strike_count": 0, "warnings": []},
        "error": message,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only live index option-chain analysis via Upstox.")
    parser.add_argument("--index", default="NIFTY", choices=sorted(INDEX_CONFIG))
    parser.add_argument("--expiry", default="nearest", help="YYYY-MM-DD or nearest/current_week/next_week/far_week/current_month/next_month/far_month")
    parser.add_argument("--window", type=int, default=12, help="Strike intervals on either side of ATM")
    parser.add_argument("--input-json", default="", help="Local normalized snapshot for offline analysis")
    args = parser.parse_args()

    try:
        if args.window < 1:
            raise ValueError("--window must be >= 1")
        if args.input_json:
            payload = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
            result = analyze_rows(
                payload.get("index", args.index), payload.get("expiry", args.expiry),
                payload["spot_ltp"], payload.get("rows", []), window=args.window,
                atm_iv=payload.get("atm_iv"), overall_pcr=payload.get("pcr"),
                session_meta=payload.get("session_meta"),
            )
        else:
            token = resolve_token()
            if not token:
                raise RuntimeError("Upstox access token not found. Set UPSTOX_ACCESS_TOKEN or configure the repository token manager.")
            spot, resolved_expiry, rows, session = fetch_live_upstox_chain(args.index, args.expiry, token)
            result = analyze_rows(args.index, resolved_expiry, spot, rows, window=args.window, session_meta=session)
        print(json.dumps(result, indent=2, allow_nan=False))
        if result.get("status") == "error":
            sys.exit(1)
    except (requests.exceptions.RequestException, RuntimeError, ValueError, KeyError, OSError, json.JSONDecodeError) as exc:
        result = _error_payload(args.index, args.expiry, str(exc))
        print(json.dumps(result, indent=2, allow_nan=False))
        sys.exit(1)


if __name__ == "__main__":
    main()