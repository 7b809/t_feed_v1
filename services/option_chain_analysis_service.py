"""Per-instrument option-chain analysis and persistent JSON event history."""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from core.config import (
    INDEX_METADATA, TIMEZONE, OPTION_CHAIN_ANALYSIS_DATA_DIR,
    OPTION_CHAIN_ANALYSIS_END_HOUR, OPTION_CHAIN_ANALYSIS_END_MINUTE,
    OPTION_CHAIN_ANALYSIS_INSTRUMENTS, OPTION_CHAIN_ANALYSIS_INTERVAL_SECONDS,
    OPTION_CHAIN_ANALYSIS_STRIKE_RANGE,
)
from core.logger import get_logger
from core.token_service import fetch_access_token
from services.option_chain_service import get_filtered_option_chain

logger = get_logger(__file__)
LOCK = threading.RLock()
TZ = ZoneInfo(TIMEZONE)
NIFTY_KEY = "NSE_INDEX|Nifty 50"


def configured_instruments():
    return [NIFTY_KEY] + [key for key in OPTION_CHAIN_ANALYSIS_INSTRUMENTS if key != NIFTY_KEY]


def _details(key):
    meta = INDEX_METADATA.get(key, {})
    name = str(meta.get("canonical") or key.rsplit("|", 1)[-1])
    return name, str(meta.get("folder") or name.lower().replace(" ", "_"))


def is_analysis_window(now=None):
    current = now.astimezone(TZ) if now else datetime.now(TZ)
    if current.weekday() >= 5:
        return False
    return time(9, 0) <= current.time().replace(tzinfo=None) <= time(
        OPTION_CHAIN_ANALYSIS_END_HOUR, OPTION_CHAIN_ANALYSIS_END_MINUTE
    )


def _num(value):
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _metrics(chain, previous_event):
    old = {}
    for row in (previous_event or {}).get("option_chain_metrics", []):
        old[(str(row["strike"]), row["side"])] = row.get("oi")
    result = []
    for row in chain:
        strike = _num(row.get("strike_price"))
        if strike is None:
            continue
        for side, option_key in (("CALL", "call_options"), ("PUT", "put_options")):
            option = row.get(option_key) or {}
            market = option.get("market_data") or {}
            greeks = option.get("option_greeks") or {}
            oi = _num(market.get("oi"))
            if oi is None:
                continue
            previous_oi = _num(old.get((str(strike), side)))
            result.append({
                "strike": strike, "side": side,
                "instrument_key": option.get("instrument_key"),
                "oi": oi, "api_prev_oi": _num(market.get("prev_oi")),
                "interval_oi_change": oi - previous_oi if previous_oi is not None else None,
                "volume": _num(market.get("volume")),
                "ltp": _num(market.get("ltp")),
                "iv": _num(greeks.get("iv")), "delta": _num(greeks.get("delta")),
                "bid_price": _num(market.get("bid_price")),
                "ask_price": _num(market.get("ask_price")),
            })
    return result


def _levels(metrics, side, spot):
    rows = [dict(row) for row in metrics if row["side"] == side]
    if not rows:
        return []
    max_oi = max((row["oi"] for row in rows), default=0) or 1
    max_add = max((max(0, row.get("interval_oi_change") or 0) for row in rows), default=0) or 1
    max_vol = max((row.get("volume") or 0 for row in rows), default=0) or 1
    for row in rows:
        row["_score"] = (
            0.65 * row["oi"] / max_oi
            + 0.25 * max(0, row.get("interval_oi_change") or 0) / max_add
            + 0.10 * (row.get("volume") or 0) / max_vol
        )
    selected = sorted(rows, key=lambda row: row["_score"], reverse=True)[:3]
    result = []
    for row in selected:
        score = row.pop("_score")
        is_call = side == "CALL"
        level_type = "RESISTANCE" if is_call else "SUPPORT"
        observation = ("Call" if is_call else "Put") + "-side OI concentration at this strike"
        change = row.get("interval_oi_change")
        if change is not None:
            observation += " with OI increasing" if change > 0 else (" with OI decreasing" if change < 0 else "")
        if abs(row["strike"] - spot) <= max(100, spot * 0.005):
            observation += "; near spot"
        result.append({
            "strike": row["strike"], "type": side, "level_type": level_type,
            "observation": observation,
            "analysis": (
                "Potential overhead resistance zone; OI alone does not prove call writing."
                if is_call else
                "Potential support zone; OI alone does not prove put writing."
            ),
            "strength": "HIGH" if score >= .75 else ("MEDIUM" if score >= .45 else "LOW"),
            "score": round(score, 4),
            "distance_from_spot": round(row["strike"] - spot, 2),
            "evidence": {key: value for key, value in row.items() if value is not None},
        })
    return sorted(result, key=lambda row: row["strike"])


def _compare(current, previous):
    old = {str(row["strike"]): row for row in previous}
    new = {str(row["strike"]): row for row in current}
    changes = []
    for strike, row in new.items():
        before = old.get(strike)
        if before is None:
            status = "NEW"
        elif row["score"] >= before.get("score", 0) + .08:
            status = "STRENGTHENING"
        elif row["score"] <= before.get("score", 0) - .08:
            status = "WEAKENING"
        else:
            continue
        changes.append({
            "change": status, "strike": row["strike"],
            "level_type": row["level_type"],
            "description": status.title() + " " + row["level_type"].lower()
                + " candidate at " + str(row["strike"]) + ".",
        })
    for strike, row in old.items():
        if strike not in new:
            changes.append({
                "change": "NO_LONGER_TOP_LEVEL", "strike": row.get("strike"),
                "level_type": row.get("level_type"),
                "description": "Previous level at " + str(row.get("strike"))
                    + " is no longer among the top candidates.",
            })
    return changes


def _load(path):
    if not path.exists():
        return {"created_at": None, "last_updated_at": None, "events": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("events", {}), dict):
            raise ValueError("Invalid event history format")
        data.setdefault("events", {})
        return data
    except Exception as exc:
        # Fail closed: never replace a corrupt/unreadable history with an empty one.
        raise RuntimeError("Cannot safely read analysis history " + str(path)) from exc


def analyze_instrument(instrument_key):
    canonical, folder = _details(instrument_key)
    token = fetch_access_token()
    snapshot = get_filtered_option_chain(
        instrument_key=instrument_key,
        strike_range=OPTION_CHAIN_ANALYSIS_STRIKE_RANGE,
        access_token=token,
    )
    chain = snapshot.get("option_chain") or []
    spot = _num(snapshot.get("last_price"))
    if spot is None or not chain:
        raise RuntimeError("Option-chain response has no spot price or rows")

    path = Path(OPTION_CHAIN_ANALYSIS_DATA_DIR) / folder / "analysis.json"
    with LOCK:
        history = _load(path)
        events = history.get("events", {})
        previous_key = next(reversed(events), None)
        previous = events.get(previous_key) if previous_key is not None else None

    metrics = _metrics(chain, previous)
    resistance = _levels(metrics, "CALL", spot)
    support = _levels(metrics, "PUT", spot)
    changes = _compare(resistance, (previous or {}).get("resistance", []))
    changes += _compare(support, (previous or {}).get("support", []))
    observations = []
    if resistance:
        nearest = min(resistance, key=lambda row: abs(row["strike"] - spot))
        observations.append("Nearest selected call resistance candidate: " + str(nearest["strike"]))
    if support:
        nearest = min(support, key=lambda row: abs(row["strike"] - spot))
        observations.append("Nearest selected put support candidate: " + str(nearest["strike"]))
    if not resistance and not support:
        view = "INSUFFICIENT_DATA"
    elif resistance and support:
        view = "RANGE / TWO-SIDED POSITIONING"
    elif resistance:
        view = "CALL-SIDE RESISTANCE VISIBLE"
    else:
        view = "PUT-SIDE SUPPORT VISIBLE"

    stamp = datetime.now(TZ).isoformat(timespec="seconds")
    event = {
        "timestamp": stamp, "spot_price": spot,
        "nearest_expiry": str(snapshot.get("nearest_expiry") or ""),
        "strike_range": snapshot.get("strike_range", OPTION_CHAIN_ANALYSIS_STRIKE_RANGE),
        "lower_bound": snapshot.get("lower_bound"), "upper_bound": snapshot.get("upper_bound"),
        "resistance": resistance, "support": support, "level_changes": changes,
        "market_analysis": observations, "overall_view": view,
        "option_chain_metrics": metrics,
    }
    with LOCK:
        history = _load(path)
        history["created_at"] = history.get("created_at") or stamp
        history["last_updated_at"] = stamp
        history["instrument"] = canonical
        history["instrument_key"] = instrument_key
        history["configuration"] = {
            "interval_seconds": OPTION_CHAIN_ANALYSIS_INTERVAL_SECONDS,
            "strike_range": OPTION_CHAIN_ANALYSIS_STRIKE_RANGE,
            "session": "Monday-Friday 09:00-15:40 Asia/Kolkata",
        }
        history.setdefault("events", {})[stamp] = event
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)
    return {"instrument": canonical, "path": str(path), "levels": len(resistance) + len(support)}


def run_option_chain_analysis():
    if not is_analysis_window():
        return {"state": "outside_session", "processed": [], "failed": []}
    processed, failed = [], []
    instruments = configured_instruments()
    logger.info("[OPTION-CHAIN-ANALYSIS] Cycle started for %d instruments", len(instruments))
    for key in instruments:
        try:
            result = analyze_instrument(key)
            processed.append(result)
            logger.info("[OPTION-CHAIN-ANALYSIS] %s saved %d levels: %s",
                        result["instrument"], result["levels"], result["path"])
        except Exception as exc:
            failed.append({"instrument_key": key, "error": str(exc)})
            logger.exception("[OPTION-CHAIN-ANALYSIS] %s failed; continuing", key)
    logger.info("[OPTION-CHAIN-ANALYSIS] Cycle finished: %d succeeded, %d failed",
                len(processed), len(failed))
    return {"state": "completed", "processed": processed, "failed": failed}
