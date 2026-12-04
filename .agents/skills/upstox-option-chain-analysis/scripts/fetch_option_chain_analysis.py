# .agents/skills/upstox-option-chain-analysis/scripts/fetch_option_chain_analysis.py
"""Read-only live index option chain fetcher and OI/buildup analyzer for Upstox."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

UPSTOX_OPTION_CHAIN_URL = "https://api.upstox.com/v2/option/chain"
UPSTOX_MARKET_QUOTE_URL = "https://api.upstox.com/v2/market-quote/quotes"

INDEX_CONFIG: dict[str, dict[str, Any]] = {
    "NIFTY": {
        "instrument_key": "NSE_INDEX|Nifty 50",
        "lot_size": 65,
        "step": 50,
    },
    "BANKNIFTY": {
        "instrument_key": "NSE_INDEX|Nifty Bank",
        "lot_size": 30,
        "step": 100,
    },
    "MIDCPNIFTY": {
        "instrument_key": "NSE_INDEX|NIFTY MID SELECT",
        "lot_size": 75,
        "step": 25,
    },
    "SENSEX": {
        "instrument_key": "BSE_INDEX|SENSEX",
        "lot_size": 20,
        "step": 100,
    },
}


def format_indian_oi(value: float | int) -> str:
    """Format raw contract OI or OI change into Crores (Cr) or Lakhs (L)."""
    num = float(value)
    sign = "-" if num < 0 else ""
    abs_val = abs(num)
    if abs_val >= 10_000_000:
        return f"{sign}{abs_val / 10_000_000:.2f} Cr"
    if abs_val >= 100_000:
        return f"{sign}{abs_val / 100_000:.2f} L"
    return f"{sign}{int(abs_val):,}"


def classify_buildup(oi_chg: float, ltp_chg: float) -> str:
    """Classify strike buildup regime from OI change and LTP change."""
    if oi_chg > 0 and ltp_chg < 0:
        return "Short Buildup"
    if oi_chg > 0 and ltp_chg > 0:
        return "Long Buildup"
    if oi_chg < 0 and ltp_chg > 0:
        return "Short Covering"
    if oi_chg < 0 and ltp_chg < 0:
        return "Long Unwinding"
    return "Neutral / Flat"


def resolve_token() -> str | None:
    """Load Upstox access token from environment, algoai token_manager, or config.json."""
    for env_key in ("UPSTOX_ACCESS_TOKEN", "UPSTOX_SANDBOX_TOKEN"):
        val = os.getenv(env_key, "").strip()
        if val:
            return val

    try:
        from algoai.core import token_manager  # type: ignore

        for fn_name in ("get_access_token", "load_token", "get_token"):
            fn = getattr(token_manager, fn_name, None)
            if callable(fn):
                token = fn()
                if isinstance(token, str) and token.strip():
                    return token.strip()
    except Exception:
        pass

    config_path = REPO_ROOT / ".agents" / "skills" / "upstox" / "config.json"
    if config_path.exists():
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            token = str(cfg.get("access_token", "")).strip()
            if token:
                return token
        except Exception:
            pass

    return None


def _upstox_get(url: str, params: dict[str, str], token: str) -> dict[str, Any]:
    """Perform authenticated GET request against Upstox REST v2."""
    query = urlencode(params)
    req = Request(
        f"{url}?{query}",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="GET",
    )
    with urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_live_upstox_chain(
    index_name: str,
    expiry: str,
    token: str,
) -> tuple[float, str, list[dict[str, Any]], dict[str, Any]]:
    """Fetch live option chain + index OHLC from Upstox v2 API."""
    cfg = INDEX_CONFIG[index_name.upper()]
    inst_key = cfg["instrument_key"]
    expiry_param = "current_week" if expiry.lower() in ("nearest", "current_week") else expiry

    chain_resp = _upstox_get(
        UPSTOX_OPTION_CHAIN_URL,
        {"instrument_key": inst_key, "expiry_date": expiry_param},
        token,
    )
    raw_items = chain_resp.get("data") or []
    if not raw_items:
        raise RuntimeError(
            f"Empty option chain returned for {index_name} (expiry={expiry_param}). "
            "Check if market is closed or expiry date is valid."
        )

    spot_ltp = float(raw_items[0].get("underlying_spot_price") or 0.0)
    resolved_expiry = str(raw_items[0].get("expiry") or expiry_param)

    # Fetch index OHLC session snapshot
    session_meta: dict[str, Any] = {
        "open": None,
        "high": None,
        "low": None,
        "prev_close": None,
        "change": None,
        "change_pct": None,
        "days_to_expiry": None,
    }
    try:
        quote_resp = _upstox_get(
            UPSTOX_MARKET_QUOTE_URL,
            {"instrument_key": inst_key},
            token,
        )
        quote_data = quote_resp.get("data") or {}
        q_item = next(iter(quote_data.values()), {}) if isinstance(quote_data, dict) else {}
        ohlc = q_item.get("ohlc") or {}
        if not spot_ltp and q_item.get("last_price"):
            spot_ltp = float(q_item["last_price"])
        prev_close = float(ohlc["close"]) if ohlc.get("close") is not None else None
        net_chg = float(q_item["net_change"]) if q_item.get("net_change") is not None else (
            round(spot_ltp - prev_close, 2) if (spot_ltp and prev_close) else None
        )
        chg_pct = (
            round((net_chg / prev_close) * 100, 2)
            if (net_chg is not None and prev_close)
            else None
        )
        session_meta.update(
            {
                "open": float(ohlc["open"]) if ohlc.get("open") is not None else None,
                "high": float(ohlc["high"]) if ohlc.get("high") is not None else None,
                "low": float(ohlc["low"]) if ohlc.get("low") is not None else None,
                "prev_close": prev_close,
                "change": net_chg,
                "change_pct": chg_pct,
            }
        )
    except Exception:
        pass

    try:
        exp_dt = dt.date.fromisoformat(resolved_expiry)
        session_meta["days_to_expiry"] = max((exp_dt - dt.date.today()).days, 0)
    except ValueError:
        pass

    rows: list[dict[str, Any]] = []
    for item in raw_items:
        strike = float(item.get("strike_price", 0))
        ce_md = (item.get("call_options") or {}).get("market_data") or {}
        ce_gk = (item.get("call_options") or {}).get("option_greeks") or {}
        pe_md = (item.get("put_options") or {}).get("market_data") or {}
        pe_gk = (item.get("put_options") or {}).get("option_greeks") or {}

        ce_oi = float(ce_md.get("oi") or 0)
        ce_prev_oi = float(ce_md.get("prev_oi") or ce_oi)
        ce_ltp = float(ce_md.get("ltp") or 0)
        ce_close = float(ce_md.get("close_price") or ce_ltp)

        pe_oi = float(pe_md.get("oi") or 0)
        pe_prev_oi = float(pe_md.get("prev_oi") or pe_oi)
        pe_ltp = float(pe_md.get("ltp") or 0)
        pe_close = float(pe_md.get("close_price") or pe_ltp)

        rows.append(
            {
                "strike": strike,
                "ce_oi": ce_oi,
                "ce_oi_chg": ce_oi - ce_prev_oi,
                "ce_ltp": ce_ltp,
                "ce_ltp_chg": round(ce_ltp - ce_close, 2),
                "ce_iv": float(ce_gk["iv"]) if ce_gk.get("iv") is not None else None,
                "ce_delta": float(ce_gk["delta"]) if ce_gk.get("delta") is not None else None,
                "pe_oi": pe_oi,
                "pe_oi_chg": pe_oi - pe_prev_oi,
                "pe_ltp": pe_ltp,
                "pe_ltp_chg": round(pe_ltp - pe_close, 2),
                "pe_iv": float(pe_gk["iv"]) if pe_gk.get("iv") is not None else None,
                "pe_delta": float(pe_gk["delta"]) if pe_gk.get("delta") is not None else None,
            }
        )

    return spot_ltp, resolved_expiry, rows, session_meta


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
    """Compute OI walls, buildup classifications, and inflection triggers."""
    if window < 1:
        raise ValueError("window must be >= 1")
    if spot_ltp <= 0:
        raise ValueError("spot_ltp must be greater than zero")

    cfg = INDEX_CONFIG.get(index_name.upper(), INDEX_CONFIG["NIFTY"])
    step = float(cfg["step"])
    lot_size = int(cfg["lot_size"])
    meta = session_meta or {}

    # Use conventional half-up strike rounding instead of Python's
    # banker's rounding (which can select the lower strike on exact ties).
    atm_strike = math.floor((spot_ltp / step) + 0.5) * step
    filtered = [r for r in rows if abs(float(r["strike"]) - atm_strike) <= (window * step)]
    filtered.sort(key=lambda r: float(r["strike"]))

    # Compute overall PCR across all provided strikes if not supplied
    if overall_pcr is None and rows:
        total_ce_oi = sum(float(r.get("ce_oi", 0)) for r in rows)
        total_pe_oi = sum(float(r.get("pe_oi", 0)) for r in rows)
        overall_pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else None

    atm_row = next((r for r in filtered if float(r["strike"]) == atm_strike), None)
    if atm_iv is None and atm_row:
        ivs = [v for v in (atm_row.get("ce_iv"), atm_row.get("pe_iv")) if v is not None]
        if ivs:
            atm_iv = round(sum(ivs) / len(ivs), 2)

    resistance_candidates = [r for r in filtered if float(r["strike"]) >= spot_ltp]
    support_candidates = [r for r in filtered if float(r["strike"]) <= spot_ltp]

    top_res = sorted(
        resistance_candidates,
        key=lambda r: (float(r.get("ce_oi", 0)), float(r.get("ce_oi_chg", 0))),
        reverse=True,
    )[:4]
    top_sup = sorted(
        support_candidates,
        key=lambda r: (float(r.get("pe_oi", 0)), float(r.get("pe_oi_chg", 0))),
        reverse=True,
    )[:4]

    resistance_strikes = []
    for r in top_res:
        ce_oi = float(r.get("ce_oi", 0))
        pe_oi = float(r.get("pe_oi", 0))
        resistance_strikes.append(
            {
                "strike": float(r["strike"]),
                "ce_oi": ce_oi,
                "ce_oi_display": format_indian_oi(ce_oi),
                "ce_oi_chg": float(r.get("ce_oi_chg", 0)),
                "ce_oi_chg_display": format_indian_oi(float(r.get("ce_oi_chg", 0))),
                "ce_ltp": float(r.get("ce_ltp", 0)),
                "ce_iv": r.get("ce_iv"),
                "ce_delta": r.get("ce_delta"),
                "strike_pcr": round(pe_oi / ce_oi, 2) if ce_oi > 0 else None,
            }
        )

    support_strikes = []
    for r in top_sup:
        ce_oi = float(r.get("ce_oi", 0))
        pe_oi = float(r.get("pe_oi", 0))
        support_strikes.append(
            {
                "strike": float(r["strike"]),
                "pe_oi": pe_oi,
                "pe_oi_display": format_indian_oi(pe_oi),
                "pe_oi_chg": float(r.get("pe_oi_chg", 0)),
                "pe_oi_chg_display": format_indian_oi(float(r.get("pe_oi_chg", 0))),
                "pe_ltp": float(r.get("pe_ltp", 0)),
                "pe_iv": r.get("pe_iv"),
                "pe_delta": r.get("pe_delta"),
                "strike_pcr": round(pe_oi / ce_oi, 2) if ce_oi > 0 else None,
            }
        )

    atm_band = [r for r in filtered if abs(float(r["strike"]) - atm_strike) <= (4 * step)]
    buildup_summary = []
    squeeze_notes: list[str] = []

    for r in atm_band:
        strike_val = float(r["strike"])
        ce_oi = float(r.get("ce_oi", 0))
        pe_oi = float(r.get("pe_oi", 0))
        ce_oi_chg = float(r.get("ce_oi_chg", 0))
        pe_oi_chg = float(r.get("pe_oi_chg", 0))

        buildup_summary.append(
            {
                "strike": strike_val,
                "ce_buildup": classify_buildup(ce_oi_chg, float(r.get("ce_ltp_chg", 0))),
                "pe_buildup": classify_buildup(pe_oi_chg, float(r.get("pe_ltp_chg", 0))),
                "ce_ltp": float(r.get("ce_ltp", 0)),
                "pe_ltp": float(r.get("pe_ltp", 0)),
                "ce_oi_display": format_indian_oi(ce_oi),
                "pe_oi_display": format_indian_oi(pe_oi),
                "ce_oi_chg_display": format_indian_oi(ce_oi_chg),
                "pe_oi_chg_display": format_indian_oi(pe_oi_chg),
            }
        )

        # Flag crowded near-spot writing that creates squeeze/trap risk
        if abs(strike_val - spot_ltp) <= step:
            if ce_oi > 0 and (ce_oi_chg / ce_oi) >= 0.40:
                squeeze_notes.append(
                    f"Heavy fresh Call addition at {strike_val:.0f} CE ({format_indian_oi(ce_oi_chg)}); "
                    f"sustained move above {strike_val:.0f} risks Call short-covering."
                )
            if pe_oi > 0 and (pe_oi_chg / pe_oi) >= 0.40:
                squeeze_notes.append(
                    f"Heavy fresh Put addition at {strike_val:.0f} PE ({format_indian_oi(pe_oi_chg)}); "
                    f"sustained slip below {strike_val:.0f} risks Put unwinding."
                )

    implied_straddle = (
        round(float(atm_row.get("ce_ltp", 0)) + float(atm_row.get("pe_ltp", 0)), 2)
        if atm_row
        else None
    )
    implied_range = (
        [round(atm_strike - implied_straddle, 2), round(atm_strike + implied_straddle, 2)]
        if implied_straddle is not None
        else None
    )

    immediate_res = resistance_strikes[0]["strike"] if resistance_strikes else atm_strike + step
    immediate_sup = support_strikes[0]["strike"] if support_strikes else atm_strike - step

    pcr_val = overall_pcr
    if pcr_val is None:
        bias = (
            f"PCR unavailable; monitor price acceptance between "
            f"{immediate_sup:.0f} support and {immediate_res:.0f} resistance."
        )
    elif pcr_val >= 1.15:
        bias = f"Bullish positioning (PCR {pcr_val:.2f}) with Put writers defending {immediate_sup:.0f}."
    elif pcr_val <= 0.75:
        bias = f"Bearish / capped upside (PCR {pcr_val:.2f}) with heavy Call supply at {immediate_res:.0f}."
    else:
        bias = (
            f"Balanced / range-bound (PCR {pcr_val:.2f}) between "
            f"{immediate_sup:.0f} support and {immediate_res:.0f} resistance."
        )

    return {
        "read_only": True,
        "status": "ok",
        "index": index_name.upper(),
        "expiry": expiry,
        "days_to_expiry": meta.get("days_to_expiry"),
        "market_lot": lot_size,
        "spot": {
            "ltp": spot_ltp,
            "open": meta.get("open"),
            "high": meta.get("high"),
            "low": meta.get("low"),
            "prev_close": meta.get("prev_close"),
            "change": meta.get("change"),
            "change_pct": meta.get("change_pct"),
        },
        "metrics": {
            "atm_strike": atm_strike,
            "atm_iv": atm_iv,
            "pcr": overall_pcr,
            "implied_straddle_points": implied_straddle,
            "implied_range": implied_range,
        },
        "levels": {
            "resistance_strikes": resistance_strikes,
            "support_strikes": support_strikes,
        },
        "buildup_summary": buildup_summary,
        "triggers": {
            "upside_breakout": f"Sustained breakout above {immediate_res:.0f} targets short-covering extension.",
            "downside_breakdown": f"Sustained breakdown below {immediate_sup:.0f} exposes lower Put bases.",
            "squeeze_notes": squeeze_notes,
            "bias_summary": bias,
        },
        "error": None,
    }


def _error_payload(index_name: str, expiry: str, message: str) -> dict[str, Any]:
    cfg = INDEX_CONFIG.get(index_name.upper(), INDEX_CONFIG["NIFTY"])
    return {
        "read_only": True,
        "status": "error",
        "index": index_name.upper(),
        "expiry": expiry,
        "days_to_expiry": None,
        "market_lot": int(cfg["lot_size"]),
        "spot": {
            "ltp": 0.0,
            "open": None,
            "high": None,
            "low": None,
            "prev_close": None,
            "change": None,
            "change_pct": None,
        },
        "metrics": {
            "atm_strike": 0.0,
            "atm_iv": None,
            "pcr": None,
            "implied_straddle_points": None,
            "implied_range": None,
        },
        "levels": {"resistance_strikes": [], "support_strikes": []},
        "buildup_summary": [],
        "triggers": {
            "upside_breakout": "Unavailable.",
            "downside_breakdown": "Unavailable.",
            "squeeze_notes": [],
            "bias_summary": "Analysis failed; inspect error field.",
        },
        "error": message,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Read-only live index option chain analysis via Upstox."
    )
    parser.add_argument(
        "--index",
        default="NIFTY",
        choices=sorted(INDEX_CONFIG.keys()),
        help="Index symbol (NIFTY, BANKNIFTY, MIDCPNIFTY, SENSEX)",
    )
    parser.add_argument(
        "--expiry",
        default="nearest",
        help="Expiry date (YYYY-MM-DD) or 'nearest' (maps to current_week)",
    )
    parser.add_argument(
        "--window",
        type=int,
        default=12,
        help="Number of strikes above and below ATM to evaluate",
    )
    parser.add_argument(
        "--input-json",
        default="",
        help="Optional local JSON snapshot file for offline testing",
    )
    args = parser.parse_args()

    if args.input_json:
        payload = json.loads(Path(args.input_json).read_text(encoding="utf-8"))
        result = analyze_rows(
            payload.get("index", args.index),
            payload.get("expiry", args.expiry),
            float(payload["spot_ltp"]),
            payload.get("rows", []),
            window=args.window,
            atm_iv=payload.get("atm_iv"),
            overall_pcr=payload.get("pcr"),
            session_meta=payload.get("session_meta"),
        )
        print(json.dumps(result, indent=2))
        return

    token = resolve_token()
    if not token:
        print(
            json.dumps(
                _error_payload(
                    args.index,
                    args.expiry,
                    "Upstox access token not found. Run fetch_token.py or set UPSTOX_ACCESS_TOKEN.",
                ),
                indent=2,
            )
        )
        sys.exit(1)

    try:
        spot_ltp, resolved_expiry, rows, session_meta = fetch_live_upstox_chain(
            args.index, args.expiry, token
        )
        result = analyze_rows(
            args.index,
            resolved_expiry,
            spot_ltp,
            rows,
            window=args.window,
            session_meta=session_meta,
        )
        print(json.dumps(result, indent=2))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(
            json.dumps(
                _error_payload(args.index, args.expiry, f"Upstox HTTP {exc.code}: {body}"),
                indent=2,
            )
        )
        sys.exit(1)
    except (URLError, RuntimeError, ValueError) as exc:
        print(json.dumps(_error_payload(args.index, args.expiry, str(exc)), indent=2))
        sys.exit(1)


if __name__ == "__main__":
    main()