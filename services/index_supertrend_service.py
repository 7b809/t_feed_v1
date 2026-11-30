"""Orchestrate index spot and normalized ATM CE/PE Supertrend signals."""
from __future__ import annotations
import math
from datetime import datetime
from typing import Any
from core.logger import get_logger
from sandbox_services.lot_size_resolver import resolve_lot_size
from sandbox_services.option_contract_service import get_nearest_expiry_option_contracts
from services.index_candle_service import fetch_merged_one_minute_candles, get_history_api
from services.index_quote_service import get_index_spot_quote
from services.index_registry import resolve_index
from services.index_service_errors import IndexSignalServiceError
from services.index_strike_service import normalize_index_strike
from services.supertrend_service import (
    get_confirmed_supertrend_signals,
    get_last_confirmed_supertrend_signal,
)

logger = get_logger(__file__)

def _contract_for_strike(contracts: list[dict[str, Any]], strike: float) -> dict[str, Any] | None:
    for contract in contracts:
        try:
            candidate = float(contract.get("strike_price"))
        except (TypeError, ValueError):
            continue
        if math.isclose(candidate, strike, rel_tol=0.0, abs_tol=1e-7):
            return contract
    return None

def _contract_metadata(contract: dict[str, Any], *, index: dict[str, Any], side: str) -> dict[str, Any]:
    instrument_key = str(contract["instrument_key"])
    segment = contract.get("segment") or instrument_key.split("|", 1)[0]
    exchange = contract.get("exchange") or index["exchange"]
    lot_size = contract.get("lot_size")
    lot_size_source = "contracts_metadata" if lot_size is not None else None
    if lot_size is None:
        try:
            lot_size = resolve_lot_size(instrument_key, symbol=index["underlying_symbol"], strict=False)
            lot_size_source = "instrument_master_or_fallback"
        except Exception:
            logger.warning("Could not resolve lot size | instrument=%s", instrument_key)
    market_data = contract.get("market_data")
    market_data = market_data if isinstance(market_data, dict) else {}
    return {
        "instrument_key": instrument_key,
        "trading_symbol": contract.get("trading_symbol"),
        "instrument_type": contract.get("instrument_type") or side,
        "exchange": exchange,
        "segment": segment,
        "underlying_key": index["underlying_key"],
        "underlying_symbol": index["underlying_symbol"],
        "expiry": contract.get("expiry"),
        "strike_price": contract.get("strike_price"),
        "lot_size": lot_size,
        "lot_size_source": lot_size_source,
        "tick_size": contract.get("tick_size"),
        "freeze_quantity": contract.get("freeze_quantity"),
        "minimum_lot": contract.get("minimum_lot"),
        "weekly": contract.get("weekly"),
        "option_ltp": market_data.get("ltp"),
    }

def get_index_ce_pe_supertrend(
    underlying_key: str | None = None,
    *,
    expiry: str | None = None,
    lookback_days: int = 11,
    now: datetime | None = None,
    include_signal_history: bool = False,
) -> dict[str, Any]:
    """Return confirmed index and ATM CE/PE Supertrend signals.

    When include_signal_history is true, include each instrument's complete
    confirmed trend-transition history so consumers can select a signal from
    an instrument-specific time window.
    """
    try:
        index = resolve_index(underlying_key)
    except ValueError as exc:
        raise IndexSignalServiceError(str(exc), status_code=422, step="INDEX_VALIDATION") from None
    spot = get_index_spot_quote(index["underlying_key"])
    strike = normalize_index_strike(index["underlying_key"], spot["last_price"])
    target_strike = float(strike["normalized_strike"])
    chain = get_nearest_expiry_option_contracts(
        underlying_key=index["underlying_key"],
        expiry=expiry,
        include_market_data=True,
        include_greeks=False,
        include_metadata=True,
    )
    if not isinstance(chain, dict) or chain.get("status") != "SUCCESS":
        error = chain.get("error") if isinstance(chain, dict) else {}
        error = error if isinstance(error, dict) else {}
        raise IndexSignalServiceError(
            error.get("message") or "Could not retrieve the nearest-expiry option chain.",
            status_code=error.get("http_status") or 502,
            step="OPTION_CHAIN",
            details={
                "underlying_key": index["underlying_key"],
                "chain_step": chain.get("step") if isinstance(chain, dict) else None,
                "chain_error": error,
            },
        )
    ce = _contract_for_strike(chain.get("ce_contracts") or [], target_strike)
    pe = _contract_for_strike(chain.get("pe_contracts") or [], target_strike)
    if ce is None or pe is None:
        raise IndexSignalServiceError(
            "The normalized ATM strike is not available for both CE and PE in the nearest expiry.",
            status_code=404,
            step="ATM_CONTRACT_RESOLUTION",
            details={
                "underlying_key": index["underlying_key"],
                "underlying_ltp": spot["last_price"],
                "normalized_strike": strike["normalized_strike"],
                "expiry_used": chain.get("expiry_used"),
                "ce_found": ce is not None,
                "pe_found": pe is not None,
            },
        )
    history_api = get_history_api()

    # Underlying index Supertrend is additional context only. If index candles
    # cannot be fetched/calculated, continue with CE/PE so an informational
    # index failure never blocks option-only execution.
    index_signal: dict[str, Any] = {"signal_type": None, "price": None, "time": None}
    index_signal_history: list[dict[str, Any]] = []
    index_signal_status = "SUCCESS"
    index_signal_error: str | None = None
    try:
        index_candles = fetch_merged_one_minute_candles(
            index["underlying_key"],
            lookback_days=lookback_days,
            now=now,
            history_api=history_api,
        )
        if include_signal_history:
            index_signal_history = get_confirmed_supertrend_signals(
                index_candles["confirmed_candles"],
                atr_period=10,
                multiplier=3.0,
                source="hl2",
            )
            if index_signal_history:
                index_signal = index_signal_history[-1]
        else:
            index_signal = get_last_confirmed_supertrend_signal(
                index_candles["confirmed_candles"],
                atr_period=10,
                multiplier=3.0,
                source="hl2",
            )
    except Exception as exc:
        index_signal_status = "UNAVAILABLE"
        index_signal_error = f"{type(exc).__name__}: {str(exc)[:300]}"
        logger.exception(
            "Supplemental underlying index Supertrend unavailable | instrument=%s",
            index["underlying_key"],
        )

    contracts: dict[str, Any] = {}
    for side, contract in (("CE", ce), ("PE", pe)):
        candle_result = fetch_merged_one_minute_candles(
            contract["instrument_key"], lookback_days=lookback_days, now=now, history_api=history_api
        )
        signal_history: list[dict[str, Any]] = []
        if include_signal_history:
            signal_history = get_confirmed_supertrend_signals(
                candle_result["confirmed_candles"], atr_period=10, multiplier=3.0, source="hl2"
            )
            signal = signal_history[-1] if signal_history else {
                "signal_type": None, "price": None, "time": None
            }
        else:
            signal = get_last_confirmed_supertrend_signal(
                candle_result["confirmed_candles"], atr_period=10, multiplier=3.0, source="hl2"
            )
        contracts[side] = {
            "contract": _contract_metadata(contract, index=index, side=side),
            "last_signal": signal,
        }
        if include_signal_history:
            contracts[side]["signal_history"] = signal_history
    underlying_result = {
        "instrument_key": index["underlying_key"],
        "symbol": index["underlying_symbol"],
        "exchange": index["exchange"],
        "segment": index["segment"],
        "spot_price": spot["last_price"],
        "quote_timestamp": spot.get("quote_timestamp"),
        "normalized_strike": strike["normalized_strike"],
        "strike_step": strike["strike_step"],
        "last_signal": index_signal,
        "supertrend_status": index_signal_status,
        "supertrend_error": index_signal_error,
    }
    if include_signal_history:
        underlying_result["signal_history"] = index_signal_history

    return {
        "status": "SUCCESS",
        "underlying": underlying_result,
        "expiry_used": chain.get("expiry_used"),
        "signal_settings": {
            "timeframe": "1minute",
            "atr_period": 10,
            "atr_multiplier": 3.0,
            "source": "hl2",
            "atr_method": "wilder_rma",
            "lookback_days": lookback_days,
            "uses_confirmed_candles_only": True,
        },
        "contracts": contracts,
    }
