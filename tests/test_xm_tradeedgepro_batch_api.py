"""Tests for the XM-TradeEdgePro batch latest-signal lookup."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.xm_tradeedgepro_feed_service import XmTradeEdgeProFeedService

IST = ZoneInfo("Asia/Kolkata")


def _service_with_runtime(signals, last_ts):
    service = object.__new__(XmTradeEdgeProFeedService)
    today = datetime.now(IST).date().isoformat()
    service._runtime = {
        "NSE_FO|52800": {
            "today_ist_date": today,
            "meta": {"trading_symbol": "NIFTY 25750 CE"},
            "signals": signals,
            "state": {"last_ts": last_ts},
            "updated_at": datetime.now(IST).isoformat(),
        }
    }
    return service


def test_batch_returns_latest_signal_when_it_matches_latest_completed_candle():
    timestamp = datetime.now(IST).replace(second=0, microsecond=0).isoformat()
    signal = {"signal": "BUY", "timestamp_iso": timestamp, "entry": 125.5}
    service = _service_with_runtime([signal], timestamp)
    result = service.latest_batch([{"instrument_key": "NSE_FO|52800", "trading_symbol": "NIFTY 25750 CE 15 DEC 26"}])[0]
    assert result["status"] == "success"
    assert result["latest_signal"] == signal
    assert result["signal_position"] == "LATEST_SIGNAL"


def test_batch_returns_last_signal_when_latest_candle_has_no_new_signal():
    latest_candle = datetime.now(IST).replace(second=0, microsecond=0)
    signal_time = (latest_candle - timedelta(minutes=1)).isoformat()
    signal = {"signal": "SELL", "timestamp_iso": signal_time}
    service = _service_with_runtime([signal], latest_candle.isoformat())
    result = service.latest_batch([{"instrument_key": "NSE_FO|52800", "trading_symbol": "NIFTY 25750 CE 15 DEC 26"}])[0]
    assert result["latest_signal"] == signal
    assert result["signal_position"] == "LAST_SIGNAL"


def test_batch_returns_no_signal_for_initialized_instrument_without_signals():
    candle_ts = datetime.now(IST).replace(second=0, microsecond=0).isoformat()
    service = _service_with_runtime([], candle_ts)
    result = service.latest_batch(["NSE_FO|52800"])[0]
    assert result["status"] == "success"
    assert result["latest_signal"] is None
    assert result["signal_position"] == "NO_SIGNAL"
    assert result["signal_count"] == 0


def test_batch_marks_missing_runtime_unavailable_without_failing_other_items():
    candle_ts = datetime.now(IST).replace(second=0, microsecond=0).isoformat()
    service = _service_with_runtime([], candle_ts)
    results = service.latest_batch([\n        {"instrument_key": "NSE_FO|52800", "trading_symbol": "NIFTY 25750 CE 15 DEC 26"},\n        {"instrument_key": "NSE_FO|52801", "trading_symbol": "NIFTY 25750 PE 15 DEC 26"},\n    ])
    assert results[0]["status"] == "success"
    assert results[1]["status"] == "unavailable"
    assert results[1]["signal_position"] == "UNAVAILABLE"


def test_batch_uses_supplied_trading_symbol_in_response():
    candle_ts = datetime.now(IST).replace(second=0, microsecond=0).isoformat()
    service = _service_with_runtime([], candle_ts)
    result = service.latest_batch([
        {
            "instrument_key": "NSE_FO|52800",
            "trading_symbol": "NIFTY 25750 CE 15 DEC 26",
        }
    ])[0]
    assert result["trading_symbol"] == "NIFTY 25750 CE 15 DEC 26"


def test_unavailable_result_keeps_supplied_trading_symbol():
    service = _service_with_runtime([], datetime.now(IST).isoformat())
    result = service.latest_batch([
        {
            "instrument_key": "NSE_FO|52801",
            "trading_symbol": "NIFTY 25750 PE 15 DEC 26",
        }
    ])[0]
    assert result["status"] == "unavailable"
    assert result["trading_symbol"] == "NIFTY 25750 PE 15 DEC 26"