"""Tests for on-demand XM-TradeEdgePro batch calculations (no runtime cache)."""
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.config import INDEX_METADATA
from app.services.xm_tradeedgepro_feed_service import (
    XmTradeEdgeProError,
    XmTradeEdgeProFeedService,
)

IST = ZoneInfo("Asia/Kolkata")


def _item(key="NSE_FO|52800", symbol="NIFTY 25750 CE 15 DEC 26"):
    return {"instrument_key": key, "trading_symbol": symbol}


def _service(monkeypatch, runtimes):
    # Deliberately omit _runtime and state_store: batch must calculate from source data.
    service = object.__new__(XmTradeEdgeProFeedService)
    monkeypatch.setattr(
        XmTradeEdgeProFeedService,
        "_metadata",
        lambda self, key: {
            "trading_symbol": key,
            "underlying": "NIFTY",
            "strike_type": "CE",
        },
    )

    async def build_runtime(self, key, meta):
        value = runtimes.get(key)
        if isinstance(value, Exception):
            raise value
        return {
            "meta": meta,
            "signals": value[0],
            "state": {"last_ts": value[1], "today_signal_count": value[2] if len(value) > 2 else len(value[0])},
            "updated_at": datetime.now(IST).isoformat(),
        }

    monkeypatch.setattr(XmTradeEdgeProFeedService, "_build_runtime", build_runtime)
    return service


def test_batch_calculates_latest_signal_without_existing_memory_runtime(monkeypatch):
    timestamp = datetime.now(IST).replace(second=0, microsecond=0).isoformat()
    signal = {"instrument": "NSE_FO|52800", "signal": "BUY", "timestamp_iso": timestamp, "entry": 125.5}
    service = _service(monkeypatch, {"NSE_FO|52800": ([signal], timestamp)})

    result = asyncio.run(service.latest_batch([_item()]))[0]

    assert result["status"] == "success"
    assert result["latest_signal"] == signal
    assert result["signal_position"] == "LATEST_SIGNAL"
    assert result["trading_symbol"] == "NIFTY 25750 CE 15 DEC 26"
    assert not hasattr(service, "_runtime")
    assert not hasattr(service, "state_store")


def test_batch_returns_last_signal_when_latest_candle_has_no_new_signal(monkeypatch):
    latest_candle = datetime.now(IST).replace(second=0, microsecond=0)
    signal_time = (latest_candle - timedelta(minutes=1)).isoformat()
    signal = {"instrument": "NSE_FO|52800", "signal": "SELL", "timestamp_iso": signal_time}
    service = _service(monkeypatch, {"NSE_FO|52800": ([signal], latest_candle.isoformat())})

    result = asyncio.run(service.latest_batch([_item()]))[0]

    assert result["latest_signal"] == signal
    assert result["signal_position"] == "LAST_SIGNAL"


def test_batch_returns_previous_trading_day_signal_when_today_has_no_signal(monkeypatch):
    today = datetime.now(IST).date()
    previous_day = (today - timedelta(days=1)).isoformat()
    signal = {
        "instrument": "NSE_FO|52800",
        "signal": "SELL",
        "timestamp_iso": f"{previous_day}T15:20:00+05:30",
        "entry": 125.5,
        "initial_sl": 130.0,
        "tp1": 120.5,
        "trade_id": "NIFTY_SELL_PREVIOUS_SESSION",
    }
    latest_candle = datetime.now(IST).replace(second=0, microsecond=0).isoformat()
    service = _service(monkeypatch, {
        "NSE_FO|52800": ([signal], latest_candle, 0),
    })

    result = asyncio.run(service.latest_batch([_item()]))[0]

    assert result["status"] == "success"
    assert result["latest_signal"] == signal
    assert result["signal_position"] == "LAST_SIGNAL"
    assert result["signal_date"] == previous_day
    assert result["today_signal_count"] == 0
    assert result["message"] == "No new signal today; showing the last available signal"


def test_batch_returns_no_signal_when_candles_exist_but_no_signal_generated(monkeypatch):
    candle_ts = datetime.now(IST).replace(second=0, microsecond=0).isoformat()
    service = _service(monkeypatch, {"NSE_FO|52800": ([], candle_ts)})

    result = asyncio.run(service.latest_batch([_item()]))[0]

    assert result["status"] == "success"
    assert result["latest_signal"] is None
    assert result["signal_position"] == "NO_SIGNAL"
    assert result["signal_count"] == 0
    assert result["today_signal_count"] == 0
    assert result["signal_date"] is None


def test_batch_isolates_unavailable_and_failed_instruments(monkeypatch):
    service = _service(monkeypatch, {
        "NSE_FO|52800": ([], datetime.now(IST).isoformat()),
        "NSE_FO|52801": XmTradeEdgeProError("No completed candles available"),
        "NSE_FO|52802": RuntimeError("Upstox request failed"),
    })

    results = asyncio.run(service.latest_batch([
        _item("NSE_FO|52800"),
        _item("NSE_FO|52801", "NIFTY 25750 PE 15 DEC 26"),
        _item("NSE_FO|52802", "NIFTY 25800 CE 15 DEC 26"),
    ]))

    assert [item["status"] for item in results] == ["success", "unavailable", "error"]
    assert results[1]["signal_position"] == "UNAVAILABLE"
    assert results[2]["signal_position"] == "ERROR"


def test_metadata_resolves_case_insensitive_canonical_index_key():
    class EmptyCatalog:
        def get(self, key):
            return None

        def all(self):
            return {}

    service = object.__new__(XmTradeEdgeProFeedService)
    service.instruments = EmptyCatalog()

    meta = service._metadata("NSE_INDEX|NIFTY 50")

    assert meta == INDEX_METADATA["NSE_INDEX|Nifty 50"]
    assert meta["strike_type"] == "INDEX"


def test_batch_uses_supplied_advanced_metadata_without_catalog_lookup(monkeypatch):
    timestamp = datetime.now(IST).replace(second=0, microsecond=0).isoformat()
    signal = {
        "instrument": "NSE_FO|58564",
        "signal": "BUY",
        "timestamp_iso": timestamp,
        "entry": 125.5,
    }
    service = _service(monkeypatch, {"NSE_FO|58564": ([signal], timestamp)})

    def unexpected_catalog_lookup(self, key):
        raise AssertionError(f"Advanced metadata should avoid catalog lookup: {key}")

    monkeypatch.setattr(
        XmTradeEdgeProFeedService, "_metadata", unexpected_catalog_lookup
    )
    result = asyncio.run(service.latest_batch([{
        "instrument_key": "NSE_FO|58564",
        "trading_symbol": "NIFTY 25450 CE 22 DEC 26",
        "metadata": {
            "instrument_key": "NSE_FO|58564",
            "canonical": "NIFTY",
            "underlying": "NIFTY",
            "strike_type": "CE",
            "strike_price": 25450,
            "expiry": "2026-12-22",
        },
    }]))[0]

    assert result["status"] == "success"
    assert result["latest_signal"] == signal
    assert result["trading_symbol"] == "NIFTY 25450 CE 22 DEC 26"


