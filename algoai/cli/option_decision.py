"""Deterministic, auditable directional assessment from validated option-chain JSON."""
from __future__ import annotations
from typing import Any

PCR_BULLISH_THRESHOLD = 1.15
PCR_BEARISH_THRESHOLD = 0.75
SPOT_CHANGE_THRESHOLD_PCT = 0.15
_CALL_MAP = {"Long Buildup": "BULLISH", "Short Covering": "BULLISH", "Short Buildup": "BEARISH", "Long Unwinding": "BEARISH"}
_PUT_MAP = {"Short Buildup": "BULLISH", "Long Unwinding": "BULLISH", "Long Buildup": "BEARISH", "Short Covering": "BEARISH"}


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if result == result and abs(result) != float("inf") else None


def _calculated_spot_change(spot: dict[str, Any]) -> float | None:
    """Calculate session change only from valid LTP and positive previous close."""
    ltp = _num(spot.get("ltp"))
    previous_close = _num(spot.get("prev_close"))
    if ltp is None or previous_close is None or previous_close <= 0:
        return None
    return (ltp - previous_close) / previous_close * 100.0


def _empty(reason: str) -> dict[str, Any]:
    return {
        "decision": "NO_CLEAR_EDGE", "underlying_direction": "UNAVAILABLE",
        "suggested_option_side": "NONE", "confidence": "LOW", "summary": reason,
        "bullish_score": 0, "bearish_score": 0, "score_margin": 0,
        "directional_evidence_groups": 0, "calculations": [],
        "supporting_evidence": [], "contradicting_evidence": [],
        "invalidation_conditions": ["Reassess only after valid market data and clearer aligned evidence."],
        "risk_notes": [reason, "Read-only analytical bias; not a trade instruction or guaranteed outcome."],
    }


def build_final_decision(source: dict[str, Any]) -> dict[str, Any]:
    """Calculate a transparent heuristic report; never fetch data or place trades."""
    if not isinstance(source, dict) or source.get("read_only") is not True:
        d = _empty("Source payload is missing or is not marked read-only.")
        return {"status": "error", "read_only": True,
                "index": source.get("index") if isinstance(source, dict) else None,
                "expiry": source.get("resolved_expiry") if isinstance(source, dict) else None,
                "final_decision": d, "market_data": {"complete_original_option_chain_json": source}}
    expiry = source.get("resolved_expiry") or source.get("expiry")
    if source.get("status") != "ok":
        d = _empty("Option-chain handler did not return status=ok; no directional conclusion was calculated.")
        return {"status": "error" if source.get("status") == "error" else "insufficient_data",
                "read_only": True, "index": source.get("index"), "expiry": expiry,
                "final_decision": d, "market_data": {"complete_original_option_chain_json": source}}

    bull = bear = groups = 0
    calculations: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    metrics = source.get("metrics") if isinstance(source.get("metrics"), dict) else {}
    pcr = _num(metrics.get("pcr"))
    pcr_signal = "UNAVAILABLE" if pcr is None else "BULLISH" if pcr >= PCR_BULLISH_THRESHOLD else "BEARISH" if pcr <= PCR_BEARISH_THRESHOLD else "NEUTRAL"
    if pcr_signal == "BULLISH": bull += 2; groups += 1
    if pcr_signal == "BEARISH": bear += 2; groups += 1
    pcr_explain = (f"PCR {pcr:.3f} meets the bullish threshold." if pcr is not None and pcr_signal == "BULLISH"
                   else f"PCR {pcr:.3f} meets the bearish threshold." if pcr is not None and pcr_signal == "BEARISH"
                   else "PCR is unavailable or inside the neutral band; no score added.")
    calculations.append({
        "indicator": "PCR", "formula": "total_put_oi / total_call_oi", "inputs": {"pcr": pcr},
        "thresholds": {"bullish_gte": PCR_BULLISH_THRESHOLD, "bearish_lte": PCR_BEARISH_THRESHOLD},
        "result": pcr, "signal": pcr_signal, "explanation": pcr_explain,
        "score_contribution": {"bullish": 2 if pcr_signal == "BULLISH" else 0, "bearish": 2 if pcr_signal == "BEARISH" else 0}})
    if pcr_signal in ("BULLISH", "BEARISH"):
        evidence.append({"indicator": "PCR", "signal": pcr_signal, "value": pcr, "explanation": pcr_explain})

    spot = source.get("spot") if isinstance(source.get("spot"), dict) else {}
    spot_validation = source.get("spot_validation") if isinstance(source.get("spot_validation"), dict) else {}
    validation_sources = spot_validation.get("sources") if isinstance(spot_validation.get("sources"), dict) else {}
    v3_ltp = validation_sources.get("upstox_ltp_v3") if isinstance(validation_sources.get("upstox_ltp_v3"), dict) else {}
    spot_reliable = spot_validation.get("status") == "OK" and spot_validation.get("validated") is True
    provider_change = _num(spot.get("change_pct"))
    validated_spot = {"ltp": _num(v3_ltp.get("last_price")), "prev_close": _num(v3_ltp.get("previous_close"))}
    change = _calculated_spot_change(validated_spot) if spot_reliable else None
    price_signal = "UNAVAILABLE" if change is None else "BULLISH" if change >= SPOT_CHANGE_THRESHOLD_PCT else "BEARISH" if change <= -SPOT_CHANGE_THRESHOLD_PCT else "NEUTRAL"
    if price_signal == "BULLISH": bull += 2; groups += 1
    if price_signal == "BEARISH": bear += 2; groups += 1
    if change is None:
        price_explain = "Underlying session change is unavailable: valid spot LTP and positive previous close are required; no score added."
    elif price_signal == "BULLISH":
        price_explain = f"Calculated underlying session change {change:.3f}% meets the bullish threshold."
    elif price_signal == "BEARISH":
        price_explain = f"Calculated underlying session change {change:.3f}% meets the bearish threshold."
    else:
        price_explain = f"Calculated underlying session change {change:.3f}% is inside the neutral band; no score added."
    discrepancy = change - provider_change if change is not None and provider_change is not None else None
    calculations.append({
        "indicator": "UNDERLYING_SESSION_CHANGE",
        "formula": "(spot_ltp - previous_close) / previous_close * 100",
        "inputs": {"option_chain_spot_ltp": spot.get("ltp"),
                   "validated_upstox_v3_ltp": validated_spot["ltp"],
                   "validated_upstox_v3_previous_close": validated_spot["prev_close"],
                   "provider_change_pct": provider_change,
                   "spot_validation_status": spot_validation.get("status", "UNAVAILABLE")},
        "provider_comparison": {"provider_change_pct": provider_change,
                                "calculated_minus_provider_pct_points": discrepancy},
        "thresholds": {"bullish_gte_pct": SPOT_CHANGE_THRESHOLD_PCT, "bearish_lte_pct": -SPOT_CHANGE_THRESHOLD_PCT},
        "result_pct": change, "signal": price_signal, "explanation": price_explain,
        "score_contribution": {"bullish": 2 if price_signal == "BULLISH" else 0, "bearish": 2 if price_signal == "BEARISH" else 0}})
    if price_signal in ("BULLISH", "BEARISH"):
        evidence.append({"indicator": "UNDERLYING_SESSION_CHANGE", "signal": price_signal, "value_pct": change,
                         "provider_change_pct": provider_change, "explanation": price_explain})

    rows = source.get("buildup_summary")
    cc = {"BULLISH": 0, "BEARISH": 0, "UNAVAILABLE": 0}
    pc = {"BULLISH": 0, "BEARISH": 0, "UNAVAILABLE": 0}
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                cc[_CALL_MAP.get(row.get("ce_buildup"), "UNAVAILABLE")] += 1
                pc[_PUT_MAP.get(row.get("pe_buildup"), "UNAVAILABLE")] += 1
    build_bull, build_bear = cc["BULLISH"] + pc["BULLISH"], cc["BEARISH"] + pc["BEARISH"]
    net = build_bull - build_bear
    build_signal = "BULLISH" if net >= 2 else "BEARISH" if net <= -2 else "MIXED_OR_NEUTRAL"
    if build_signal == "BULLISH": bull += 1; groups += 1
    if build_signal == "BEARISH": bear += 1; groups += 1
    build_explain = "Call and Put buildup labels are mapped to underlying direction; only a net imbalance of at least two classifications scores."
    calculations.append({
        "indicator": "NEAR_ATM_OPTION_BUILDUP",
        "formula": "bullish_classification_count - bearish_classification_count",
        "inputs": {"near_atm_rows": len(rows) if isinstance(rows, list) else 0, "call_classifications": cc, "put_classifications": pc},
        "thresholds": {"bullish_net_gte": 2, "bearish_net_lte": -2}, "result_net": net,
        "signal": build_signal, "explanation": build_explain,
        "score_contribution": {"bullish": 1 if build_signal == "BULLISH" else 0, "bearish": 1 if build_signal == "BEARISH" else 0}})
    if build_signal in ("BULLISH", "BEARISH"):
        evidence.append({"indicator": "NEAR_ATM_OPTION_BUILDUP", "signal": build_signal,
                         "value": {"bullish_count": build_bull, "bearish_count": build_bear, "net": net},
                         "explanation": build_explain})

    margin = abs(bull - bear)
    if not spot_reliable:
        decision, direction, side = "NO_CLEAR_EDGE", "UNAVAILABLE", "NONE"
        confidence = "LOW"
        summary = "Spot validation is missing, stale or inconsistent; directional decisions are blocked until independent Upstox V3 LTP and I1 OHLC checks pass."
    elif bull - bear >= 2 and groups >= 2: decision, direction, side = "CALL_BIAS", "BULLISH", "CALL"
    elif bear - bull >= 2 and groups >= 2: decision, direction, side = "PUT_BIAS", "BEARISH", "PUT"
    else: decision, direction, side = "NO_CLEAR_EDGE", "NEUTRAL", "NONE"
    if spot_reliable:
        if decision == "NO_CLEAR_EDGE": confidence, summary = "LOW", "No directional edge met both the score-margin and independent-evidence requirements."
        elif margin >= 5 and groups >= 3: confidence, summary = "HIGH", f"{decision} has score margin {margin} across {groups} evidence groups."
        elif margin >= 3: confidence, summary = "MODERATE", f"{decision} has score margin {margin} across {groups} evidence groups."
        else: confidence, summary = "LOW", f"{decision} meets the minimum rule but has limited score separation; confirmation is important."

    totals = source.get("option_totals") if isinstance(source.get("option_totals"), dict) else {}
    coverage = totals.get("oi_change_coverage") if isinstance(totals.get("oi_change_coverage"), dict) else {}
    levels = source.get("levels") if isinstance(source.get("levels"), dict) else {}
    quality = source.get("data_quality") if isinstance(source.get("data_quality"), dict) else {}
    risk = [
        "Directional bias describes the underlying, not a guarantee that Call or Put premium rises.",
        "PCR and OI positioning change quickly; confirm with live price action.",
        "Greeks, IV, theta decay, liquidity, spread and expiry affect option premiums independently.",
        "Thresholds are heuristics, not calibrated probabilities or a backtested win rate.",
        "This report is read-only analysis, not an order instruction.",
    ] + [str(w) for w in quality.get("warnings", [])]
    validation_warnings = spot_validation.get("warnings") if isinstance(spot_validation.get("warnings"), list) else []
    risk.extend(str(w) for w in validation_warnings)
    if not spot_reliable:
        risk.append("Directional decision is blocked because independent Upstox V3 spot validation did not pass.")
    if change is None:
        risk.append("Underlying session-change scoring was skipped because validated Upstox V3 LTP and positive previous close were unavailable or spot validation did not pass.")
    if discrepancy is not None and abs(discrepancy) >= 0.01:
        risk.append(f"Provider change_pct differs from the LTP/previous-close calculation by {discrepancy:+.3f} percentage points; scoring uses the calculated value.")
    total_rows = _num(coverage.get("total_rows")) or 0
    if total_rows:
        risk.append(f"OI-change coverage: Call {int(_num(coverage.get('call_rows')) or 0)}/{int(total_rows)}; Put {int(_num(coverage.get('put_rows')) or 0)}/{int(total_rows)} rows.")
    risk = list(dict.fromkeys(risk))
    winner = "BULLISH" if decision == "CALL_BIAS" else "BEARISH" if decision == "PUT_BIAS" else None
    support = [e for e in evidence if winner and e["signal"] == winner]
    oppose = [e for e in evidence if winner and e["signal"] != winner]
    invalidation = (["Bullish bias weakens if spot loses nearby support and session strength reverses."] if decision == "CALL_BIAS"
                    else ["Bearish bias weakens if spot reclaims nearby resistance and session weakness reverses."] if decision == "PUT_BIAS"
                    else ["Reassess after price, PCR and near-ATM buildup provide clearer aligned evidence."])
    return {
        "status": "ok", "read_only": True, "index": source.get("index"), "expiry": expiry,
        "final_decision": {
            "decision": decision, "underlying_direction": direction, "suggested_option_side": side,
            "confidence": confidence, "summary": summary, "bullish_score": bull, "bearish_score": bear,
            "score_margin": margin, "directional_evidence_groups": groups, "calculations": calculations,
            "supporting_evidence": support, "contradicting_evidence": oppose,
            "invalidation_conditions": invalidation, "risk_notes": risk,
            "context": {"pcr": pcr, "spot_change_pct": change, "provider_spot_change_pct": provider_change,
                        "call_oi_change": totals.get("call_oi_change"), "put_oi_change": totals.get("put_oi_change"),
                        "spot_validation": spot_validation,
                        "support_levels": levels.get("support_strikes", []), "resistance_levels": levels.get("resistance_strikes", []),
                        "atm_greeks": source.get("greeks"), "data_quality": quality}},
        "market_data": {"complete_original_option_chain_json": source,
                        "spot_validation": spot_validation}}
