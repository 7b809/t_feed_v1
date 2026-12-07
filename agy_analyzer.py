"""Run Antigravity analysis and enforce a safe, readable response schema."""
import json
import math
import subprocess
import threading

from config import settings
from core.logger import get_logger

_AGY_LOCK = threading.Lock()
logger = get_logger(__name__)

_DEFAULT_TEXT_FIELDS = ("market_summary", "oi_buildup_takeaway", "final_view")
_VERBOSE_TEXT_FIELDS = (
    "market_summary", "oi_buildup_takeaway", "oi_analysis", "volatility_notes",
    "expiry_context", "detailed_reasoning", "final_view",
)
_VERBOSE_LIST_FIELDS = ("key_observations", "risk_notes", "data_limitations")


def _build_prompt(snapshot: dict, verbose: bool) -> str:
    common_rules = (
        f"You are an intraday {snapshot.get('index', 'NIFTY')} options analyst. Analyze ONLY the supplied JSON snapshot. "
        "Do not use outside/live data, make assumptions about missing values, or invent facts. "
        "Use clear, simple everyday English. Explain technical terms in plain words or avoid them. "
        "Be professional, neutral, concise, and specific. Do not give guaranteed predictions or "
        "tell the user to buy or sell. Clearly distinguish observed facts from possible scenarios. "
        "Use only support/resistance levels that exactly match strikes in the supplied snapshot. "
        "The application has already selected a CE/PE contract and calculated an indicative "
        "option-premium estimate for each baseline scenario using current LTP, Delta and Gamma. "
        "The application attaches all scenario price, confidence score and contract fields directly "
        "from the source. Do not calculate, modify, repeat or invent premium values, scores, "
        "confidence labels, contract identifiers or strikes in your scenario note. Explain the "
        "market/OI context only. If projection_status is unavailable, explain that the supplied "
        "estimate could not be calculated. The projection is an indicative Delta-Gamma approximation, "
        "not a full option-pricing model; Theta is intentionally excluded."
    )
    if verbose:
        response_rules = (
            "Return ONLY one valid JSON object, without markdown fences, using exactly these keys: "
            "market_bias ('BULLISH'|'BEARISH'|'RANGE'), support_level (number or null), "
            "resistance_level (number or null), market_summary (plain-English overview), "
            "oi_buildup_takeaway (explain what buyers/sellers appear to be doing), "
            "key_observations (array of concise strings), oi_analysis (detailed explanation of "
            "available Call/Put open-interest and changes), volatility_notes (explain available IV "
            "and Greeks only when present), expiry_context (explain expiry-related risk only when "
            "supported), detailed_reasoning (how the conclusion follows from the data), "
            "scenarios (array of objects with if_index_reaches and note only), risk_notes "
            "(array of strings), data_limitations (array of strings), final_view (short conclusion). "
            "For each scenario, use note only for the underlying-market/OI explanation. Do not "
            "include option prices, scores, confidence labels, strikes or instrument identifiers in "
            "note; the application appends validated numerical details and projection quality separately. "
            "Explain terms such as PCR, OI, IV and Greeks simply."
        )
    else:
        response_rules = (
            "Return ONLY one valid JSON object, without markdown fences, using exactly these keys: "
            "market_bias ('BULLISH'|'BEARISH'|'RANGE'), support_level (number or null), "
            "resistance_level (number or null), market_summary (one or two short plain-English "
            "sentences), oi_buildup_takeaway (one or two short sentences explaining buyer/seller "
            "activity without dumping raw figures), scenarios (array of objects with "
            "if_index_reaches and note only), final_view (one or two short sentences). "
            "For each scenario, note only the relevant underlying-market/OI context. Do not include "
            "option prices, scores, confidence labels, strikes or instrument identifiers in note; "
            "the application attaches validated scenario details separately. If projection_status "
            "is unavailable, say that the estimate is unavailable. Do not return the option chain, "
            "raw data, instrument keys, internal reasoning, or lengthy technical explanations. "
            "Scenario levels must match baseline_scenarios exactly. Use simple words for beginners."
        )
    return f"{common_rules}\n{response_rules}\n\nSNAPSHOT:\n{json.dumps(snapshot, ensure_ascii=False)}"


def _parse_response(raw_output: str) -> dict:
    cleaned = (raw_output or "").strip()
    fence = chr(96) * 3
    if cleaned.startswith(fence):
        cleaned = "\n".join(
            line for line in cleaned.splitlines()
            if not line.strip().startswith(fence)
        ).strip()
    start = cleaned.find("{")
    if start < 0:
        raise ValueError("No JSON object found in AGY response")
    parsed, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object")
    return parsed


def _safe_text(value, max_length: int = 1600) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split()).strip()
    return value[:max_length] if value else None


def _safe_string_list(value, max_items: int = 12) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value[:max_items]:
        cleaned = _safe_text(item, 700)
        if cleaned:
            result.append(cleaned)
    return result


def _safe_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(float(value)):
        return None
    return value


def _supported_level(value, snapshot: dict):
    number = _safe_number(value)
    if number is None:
        return None
    strikes = {
        round(float(row["strike"]), 2)
        for row in (snapshot.get("option_chain") or [])
        if isinstance(row, dict) and _safe_number(row.get("strike")) is not None
    }
    return number if round(float(number), 2) in strikes else None


def _safe_scenarios(value, snapshot: dict, verbose: bool) -> list[dict]:
    """Attach scenario prices and confidence only from application-generated data."""
    source_items = {}
    for source_item in snapshot.get("baseline_scenarios") or []:
        if not isinstance(source_item, dict):
            continue
        level = _safe_number(source_item.get("if_index_reaches", source_item.get("if_nifty_reaches")))
        if level is not None:
            source_items[round(float(level), 2)] = source_item

    generated_notes = {}
    if isinstance(value, list):
        for item in value:
            if not isinstance(item, dict):
                continue
            level = _safe_number(item.get("if_index_reaches", item.get("if_nifty_reaches")))
            note = _safe_text(item.get("note"), 700)
            if level is not None and note:
                generated_notes[round(float(level), 2)] = note

    result = []
    for level, source in source_items.items():
        score = source.get("projection_confidence_points")
        if isinstance(score, bool) or not isinstance(score, int) or not 0 <= score <= 6:
            score = 0
        confidence = source.get("projection_confidence")
        if confidence not in {"low", "medium", "high"}:
            confidence = "low"
        row = {
            "if_index_reaches": source.get("if_index_reaches", source.get("if_nifty_reaches")),
            "if_nifty_reaches": source.get("if_index_reaches", source.get("if_nifty_reaches")),
            "option_type": source.get("option_type"),
            "strike": _safe_number(source.get("strike")),
            "expiry": _safe_text(source.get("expiry"), 40),
            "current_ltp": _safe_number(source.get("current_ltp")),
            "projected_ltp": _safe_number(source.get("projected_ltp")),
            "premium_change": _safe_number(source.get("premium_change")),
            "premium_change_pct": _safe_number(source.get("premium_change_pct")),
            "projection_status": source.get("projection_status", "unavailable"),
            "projection_score": f"{score}/6",
            "projection_confidence": confidence,
            "projection_limitations": _safe_string_list(
                source.get("projection_limitations"), max_items=8
            ),
            "note": generated_notes.get(level) or _safe_text(source.get("note"), 700)
                or "Option-premium projection is unavailable.",
        }
        if source.get("projection_status") == "unavailable":
            row["projection_reason"] = _safe_text(source.get("projection_reason"), 500)
        if verbose:
            row.update({
                "underlying_move_points": _safe_number(source.get("underlying_move_points")),
                "contract": _safe_text(source.get("contract"), 160),
                "iv": _safe_number(source.get("iv")),
                "delta": _safe_number(source.get("delta")),
                "gamma": _safe_number(source.get("gamma")),
                "theta": _safe_number(source.get("theta")),
                "vega": _safe_number(source.get("vega")),
                "projection_method": _safe_text(source.get("projection_method"), 80),
                "projection_score_details": _safe_string_list(
                    source.get("projection_score_details"), max_items=8
                ),
                "projection_assumptions": _safe_string_list(
                    source.get("projection_assumptions"), max_items=10
                ),
                "projection_components": {
                    key: _safe_number(val)
                    for key, val in (source.get("projection_components") or {}).items()
                    if key in {"delta_effect", "gamma_effect", "theta_effect", "horizon_minutes"}
                    and _safe_number(val) is not None
                },
            })
        result.append(row)
    return result


def sanitize_analysis(analysis: dict, snapshot: dict, verbose: bool = False) -> dict:
    """Allowlist response fields and validate values before returning them."""
    if not isinstance(analysis, dict):
        return {"error": "invalid_agy_response"}
    if analysis.get("error"):
        result = {"error": _safe_text(analysis.get("error"), 200) or "agy_failed"}
        if isinstance(analysis.get("timeout_seconds"), (int, float)):
            result["timeout_seconds"] = analysis["timeout_seconds"]
        if isinstance(analysis.get("returncode"), int):
            result["returncode"] = analysis["returncode"]
        return result

    allowed_text = _VERBOSE_TEXT_FIELDS if verbose else _DEFAULT_TEXT_FIELDS
    result = {}
    bias = analysis.get("market_bias")
    if isinstance(bias, str) and bias.upper() in {"BULLISH", "BEARISH", "RANGE"}:
        result["market_bias"] = bias.upper()
    for key in ("support_level", "resistance_level"):
        if key in analysis:
            result[key] = _supported_level(analysis.get(key), snapshot)
    for key in allowed_text:
        cleaned = _safe_text(analysis.get(key))
        if cleaned:
            result[key] = cleaned
    result["scenarios"] = _safe_scenarios(analysis.get("scenarios"), snapshot, verbose)
    if verbose:
        for key in _VERBOSE_LIST_FIELDS:
            values = _safe_string_list(analysis.get(key))
            if values:
                result[key] = values
    if not result:
        return {"error": "empty_agy_analysis"}
    return result


def analyze_with_agy(snapshot: dict, verbose: bool = False) -> dict:
    """Invoke Antigravity analysis and return a validated concise or detailed analysis."""
    prompt = _build_prompt(snapshot, verbose)
    try:
        with _AGY_LOCK:
            process = subprocess.run(
                ["agy", "-p", prompt],
                capture_output=True,
                text=True,
                timeout=settings.agy_timeout_seconds,
                check=False,
            )
    except subprocess.TimeoutExpired:
        logger.error("Antigravity analysis timed out after %ss", settings.agy_timeout_seconds)
        return {"error": "agy_timeout", "timeout_seconds": settings.agy_timeout_seconds}
    except FileNotFoundError:
        logger.error("Antigravity CLI executable 'agy' was not found")
        return {"error": "agy_not_installed"}
    if process.returncode != 0:
        logger.error("Antigravity CLI failed with return code %s", process.returncode)
        return {"error": "agy_failed", "returncode": process.returncode}
    try:
        parsed = _parse_response(process.stdout)
    except (json.JSONDecodeError, ValueError):
        logger.warning("Antigravity returned output that was not a valid JSON object")
        return {"error": "invalid_agy_response"}
    return sanitize_analysis(parsed, snapshot, verbose=verbose)
