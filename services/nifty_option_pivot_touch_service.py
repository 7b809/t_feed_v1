"""Additional NIFTY option-pivot touch source.

The existing four-index OR touch detector remains unchanged. This adds four
NIFTY option contracts derived from NIFTY index R3/S3 (R3-CE, R3-PE, S3-CE,
S3-PE). Each contract receives independent opening-candle R3/S3 levels.

Preparation is best-effort per contract. Failed targets are retried after a
cooldown and never disable the original index touch path.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from core.candle_fetcher import CandleFetchError, CandleFetcher
from core.config import NIFTY_STRIKE_STEP, TIMEZONE
from core.instrument_search_service import InstrumentSearchError, compute_atm_strike
from core.logger import get_logger
from core.or_levels_calculator import compute_or_levels, pick_first_candle

logger = get_logger(__file__)
NIFTY_INDEX_KEY = "NSE_INDEX|Nifty 50"
_RETRY_SECONDS = 60


class NiftyOptionPivotTouchService:
    """Prepare, subscribe and detect touches for the four derived NIFTY options."""

    def __init__(self, access_token: str, search_service, fetcher=None):
        self.search = search_service
        self.fetcher = fetcher or CandleFetcher(access_token)
        self._trade_date: str | None = None
        self._targets: dict[tuple[int, str], dict] = {}
        self._retry_after: dict[tuple[int, str], float] = {}
        self._monitors: dict[str, dict] = {}

    def prepare(self, nifty_index_payload: dict | None) -> list[dict]:
        """Resolve target contracts and calculate each contract's own R3/S3."""
        today = datetime.now(ZoneInfo(TIMEZONE)).date().isoformat()
        if today != self._trade_date:
            self._trade_date = today
            self._targets.clear()
            self._retry_after.clear()
            self._monitors.clear()

        index_levels = (nifty_index_payload or {}).get("levels") or {}
        desired: dict[tuple[int, str], list[dict]] = {}
        for level_name in ("R3", "S3"):
            try:
                reference_value = float(index_levels.get(level_name))
            except (TypeError, ValueError):
                logger.warning("Option monitor skipped: invalid NIFTY %s=%r", level_name, index_levels.get(level_name))
                continue
            if reference_value <= 0:
                logger.warning("Option monitor skipped: non-positive NIFTY %s=%r", level_name, reference_value)
                continue
            strike = compute_atm_strike(reference_value, NIFTY_STRIKE_STEP)
            for option_type in ("CE", "PE"):
                desired.setdefault((strike, option_type), []).append({
                    "reference_level_name": level_name,
                    "reference_level_value": reference_value,
                    "strike": strike,
                    "option_type": option_type,
                })

        now = time.time()
        for target, references in desired.items():
            if target in self._targets:
                self._targets[target]["references"] = references
                continue
            if now < self._retry_after.get(target, 0.0):
                continue
            strike, option_type = target
            try:
                instrument = self.search.search_nifty_option_at_strike(
                    float(references[0]["reference_level_value"]),
                    option_type,
                    strike=strike,
                )
                instrument_key = instrument.get("instrument_key")
                if not instrument_key:
                    raise InstrumentSearchError(f"No instrument_key for {strike} {option_type}")
                # The search client's final ATM fallback can be broader than
                # the requested strike. Never silently monitor a different
                # contract: validate the actual provider result before history.
                try:
                    actual_strike = float(instrument.get("strike_price"))
                except (TypeError, ValueError):
                    actual_strike = None
                actual_type = (instrument.get("instrument_type") or "").upper()
                if (
                    actual_strike is None
                    or abs(actual_strike - float(strike)) > 1e-6
                    or actual_type != option_type
                ):
                    raise InstrumentSearchError(
                        "Search returned a mismatched option contract: "
                        f"requested={strike} {option_type}, "
                        f"received={instrument.get('strike_price')} {actual_type}"
                    )
                candles = self.fetcher.fetch_intraday_candles(instrument_key)
                first = pick_first_candle(candles)
                if not first:
                    raise CandleFetchError(f"No opening candle for {instrument_key}")
                own_levels = compute_or_levels(first)
                self._targets[target] = {
                    "instrument": instrument,
                    "candles": candles,
                    "first_candle": first,
                    "levels": own_levels,
                    "references": references,
                }
                self._retry_after.pop(target, None)
                logger.info(
                    "NIFTY option-pivot monitor ready | %s | own_R3=%.2f own_S3=%.2f | refs=%s",
                    instrument.get("trading_symbol") or instrument_key,
                    own_levels["R3"], own_levels["S3"],
                    [r["reference_level_name"] for r in references],
                )
            except Exception:
                self._retry_after[target] = now + _RETRY_SECONDS
                logger.exception(
                    "Could not prepare option monitor | strike=%s type=%s; retry in %ss",
                    strike, option_type, _RETRY_SECONDS,
                )

        # A strike may round identically from index R3 and S3. Monitor its
        # contract once while retaining both reference labels.
        monitors: dict[str, dict] = {}
        for target, item in self._targets.items():
            if target not in desired:
                continue
            instrument = item["instrument"]
            key = instrument.get("instrument_key")
            if not key:
                continue
            monitors[key] = {
                "instrument": instrument,
                "candles": item["candles"],
                "first_candle": item["first_candle"],
                "levels": item["levels"],
                "references": list(item["references"]),
            }
        self._monitors = monitors
        return list(monitors.values())

    def detect_live_touches(self, nifty_index_payload: dict | None, health: dict, feed) -> list[dict]:
        monitors = self.prepare(nifty_index_payload)
        keys = [(m.get("instrument") or {}).get("instrument_key") for m in monitors]
        if feed and keys:
            feed.subscribe([key for key in keys if key])

        quotes = (health or {}).get("instruments") or {}
        nifty_ltp = (quotes.get(NIFTY_INDEX_KEY) or {}).get("ltp")
        # Isolation routing and the execution-mode snapshot require a valid
        # underlying spot reference. Do not emit an option touch until it is
        # available; the next scan retries naturally.
        if nifty_ltp is None:
            return []

        touches = []
        for monitor in monitors:
            key = (monitor.get("instrument") or {}).get("instrument_key")
            touch = self._make_touch(
                monitor,
                (quotes.get(key) or {}).get("ltp"),
                underlying_ltp=nifty_ltp,
            )
            if touch:
                touches.append(touch)
        return touches

    def historical_monitors(self, nifty_index_payload: dict | None) -> list[dict]:
        """Prepare the same four contracts and retain their complete session candles."""
        return self.prepare(nifty_index_payload)

    def detect_historical_touches(self, minute: str) -> list[dict]:
        touches = []
        for monitor in self._monitors.values():
            close = self._close_at(monitor.get("candles") or [], minute)
            touch = self._make_touch(monitor, close, detected_at=minute)
            if touch:
                touches.append(touch)
        return touches

    @staticmethod
    def _close_at(candles: list[dict], minute: str) -> float | None:
        for candle in candles:
            if candle.get("timestamp") == minute:
                try:
                    return float(candle.get("close"))
                except (TypeError, ValueError):
                    return None
        return None

    @staticmethod
    def _make_touch(
        monitor: dict,
        ltp: Any,
        detected_at: str | None = None,
        underlying_ltp: Any = None,
    ) -> dict | None:
        try:
            price = float(ltp)
        except (TypeError, ValueError):
            return None
        if price <= 0:
            return None

        levels = monitor.get("levels") or {}
        # Apply the same midpoint-threshold semantics as the original
        # four-index detector, but against this option contract's own OR pivots.
        r3_threshold = levels.get("R3_Threshold")
        s3_threshold = levels.get("S3_Threshold")
        if r3_threshold is not None and price >= float(r3_threshold):
            side = "R3"
            trigger_level = float(r3_threshold)
            trigger_level_name = "R3_Threshold"
        elif s3_threshold is not None and price <= float(s3_threshold):
            side = "S3"
            trigger_level = float(s3_threshold)
            trigger_level_name = "S3_Threshold"
        else:
            return None

        instrument = monitor.get("instrument") or {}
        references = monitor.get("references") or []
        primary = references[0] if references else {}
        try:
            underlying_price = (
                float(underlying_ltp) if underlying_ltp is not None else None
            )
            if underlying_price is not None and underlying_price <= 0:
                underlying_price = None
        except (TypeError, ValueError):
            underlying_price = None
        return {
            "index_key": NIFTY_INDEX_KEY,
            "priority_index_key": NIFTY_INDEX_KEY,
            "canonical": "NIFTY",
            "side": side,
            "trigger_level": trigger_level,
            "trigger_level_name": trigger_level_name,
            "trigger_value": price,
            "index_ltp_at_touch": underlying_price,
            "trigger_instrument_ltp": price,
            "detected_at": detected_at or datetime.now(ZoneInfo(TIMEZONE)).isoformat(),
            "level_ref": dict(levels),
            "first_candle": monitor.get("first_candle"),
            "source": "nifty_option_pivot",
            "trigger_instrument_key": instrument.get("instrument_key"),
            "trigger_trading_symbol": instrument.get("trading_symbol"),
            "trigger_option_type": instrument.get("instrument_type"),
            "trigger_strike": instrument.get("strike_price"),
            "reference_index_level": primary.get("reference_level_name"),
            "reference_index_level_value": primary.get("reference_level_value"),
            "reference_index_levels": references,
            "option_pivot_levels": dict(levels),
        }
