from services.nifty_option_pivot_touch_service import NiftyOptionPivotTouchService
from services.touch_arbitration_service import arbitrate_touches


class FakeSearch:
    def search_nifty_option_at_strike(self, reference_ltp, option_type, strike=None):
        return {
            "instrument_key": f"NSE_FO|{strike}{option_type}",
            "trading_symbol": f"NIFTY {strike} {option_type}",
            "instrument_type": option_type,
            "strike_price": strike,
        }


class FakeFetcher:
    def fetch_intraday_candles(self, instrument_key):
        return [{
            "timestamp": "2026-12-01T09:15:00+05:30",
            "open": 100.0,
            "high": 110.0,
            "low": 90.0,
            "close": 105.0,
        }]


def test_prepare_builds_r3_and_s3_ce_pe_monitors():
    service = NiftyOptionPivotTouchService(
        "token", FakeSearch(), fetcher=FakeFetcher()
    )

    monitors = service.prepare({
        "levels": {"R3": 22100.0, "S3": 21900.0}
    })

    assert len(monitors) == 4
    assert {
        (item["instrument"]["strike_price"], item["instrument"]["instrument_type"])
        for item in monitors
    } == {
        (22100, "CE"), (22100, "PE"),
        (21900, "CE"), (21900, "PE"),
    }
    assert all(item["levels"]["R3"] == 130.0 for item in monitors)
    assert all(item["levels"]["S3"] == 70.0 for item in monitors)
    assert all(item["levels"]["R3_Threshold"] == 125.0 for item in monitors)
    assert all(item["levels"]["S3_Threshold"] == 75.0 for item in monitors)


def test_option_touch_contains_source_and_trigger_contract_metadata():
    monitor = {
        "instrument": {
            "instrument_key": "NSE_FO|22100CE",
            "trading_symbol": "NIFTY 22100 CE",
            "instrument_type": "CE",
            "strike_price": 22100,
        },
        "levels": {
            "R3": 130.0, "S3": 70.0,
            "R3_Threshold": 125.0, "S3_Threshold": 75.0,
        },
        "first_candle": {"high": 110.0, "low": 90.0},
        "references": [{
            "reference_level_name": "R3",
            "reference_level_value": 22100.0,
        }],
    }

    touch = NiftyOptionPivotTouchService._make_touch(
        monitor, 125.0, detected_at="2026-12-01T10:00:00+05:30",
        underlying_ltp=22050.0,
    )

    assert touch is not None
    assert touch["source"] == "nifty_option_pivot"
    assert touch["canonical"] == "NIFTY"
    assert touch["side"] == "R3"
    assert touch["trigger_instrument_key"] == "NSE_FO|22100CE"
    assert touch["trigger_trading_symbol"] == "NIFTY 22100 CE"
    assert touch["trigger_strike"] == 22100
    assert touch["trigger_level"] == 125.0
    assert touch["trigger_level_name"] == "R3_Threshold"
    assert touch["trigger_instrument_ltp"] == 125.0
    assert touch["index_ltp_at_touch"] == 22050.0


def test_invalid_or_non_positive_option_ltp_does_not_trigger():
    monitor = {
        "instrument": {"instrument_key": "NSE_FO|22100CE"},
        "levels": {"R3": 130.0, "S3": 70.0},
        "references": [],
    }
    assert NiftyOptionPivotTouchService._make_touch(monitor, None) is None
    assert NiftyOptionPivotTouchService._make_touch(monitor, "bad") is None
    assert NiftyOptionPivotTouchService._make_touch(monitor, 0) is None


def test_arbitration_prefers_existing_index_or_when_priority_is_equal():
    index_touch = {
        "index_key": "NSE_INDEX|Nifty 50",
        "canonical": "NIFTY",
        "side": "R3",
        "trigger_level": 100.0,
        "trigger_value": 101.0,
        "source": "index_or",
    }
    option_touch = {
        **index_touch,
        "source": "nifty_option_pivot",
        "trigger_instrument_key": "NSE_FO|22100CE",
    }

    winner = arbitrate_touches([option_touch, index_touch])

    assert winner["source"] == "index_or"
    assert len(winner["simultaneous_touches"]) == 1
    assert winner["simultaneous_touches"][0]["source"] == "nifty_option_pivot"



def test_backfill_finds_option_touch_on_historical_minute():
    from services.isolation_backfill_service import IsolationBackfillService

    class FakeOptionService:
        _monitors = {
            "NSE_FO|22100CE": {
                "candles": [{
                    "timestamp": "2026-12-01T09:16:00+05:30",
                    "close": 130.0,
                }]
            }
        }

        def detect_historical_touches(self, minute):
            if minute != "2026-12-01T09:16:00+05:30":
                return []
            return [{
                "index_key": "NSE_INDEX|Nifty 50",
                "canonical": "NIFTY",
                "side": "R3",
                "trigger_level": 130.0,
                "trigger_level_name": "R3",
                "trigger_value": 130.0,
                "index_ltp_at_touch": 130.0,
                "detected_at": minute,
                "source": "nifty_option_pivot",
                "trigger_instrument_key": "NSE_FO|22100CE",
            }]

    class FakeDetector:
        def detect(self, index_key, close, levels):
            return None

    class FakeIsolationService:
        option_pivot_touches = FakeOptionService()
        detector = FakeDetector()

    backfill = IsolationBackfillService.__new__(IsolationBackfillService)
    backfill.iso = FakeIsolationService()

    candles = {
        "NSE_INDEX|Nifty 50": [
            {"timestamp": "2026-12-01T09:16:00+05:30", "close": 22050.0}
        ]
    }
    result = backfill._find_first_touch(
        candles,
        {"NSE_INDEX|Nifty 50": {"canonical": "NIFTY", "levels": {}}},
    )

    assert result is not None
    assert result["minute"] == "2026-12-01T09:16:00+05:30"
    assert result["winner"]["source"] == "nifty_option_pivot"
    assert result["winner"]["nifty_ltp_at_touch"] == 22050.0
