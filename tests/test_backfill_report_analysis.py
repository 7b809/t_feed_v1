from scripts.backfill_report_analysis import build_daily_analysis, build_late_analysis


def test_daily_backfill_reads_full_symbols_and_signal_values():
    document = {
        "market_snapshot": {
            "underlying": "NIFTY",
            "contracts": {
                "CE": {"contract": {"trading_symbol": "NIFTY 25800 CE 10 DEC 26"}},
                "PE": {"contract": {"trading_symbol": "NIFTY 25800 PE 10 DEC 26"}},
            },
        },
        "signals": {
            "nifty": {"signal_type": "BULLISH", "price": 25759.05, "signal_time": "2026-12-07T14:46:00+05:30"},
            "atm_ce": {"signal_type": "BULLISH", "price": 41.55, "signal_time": "2026-12-07T14:44:00+05:30"},
            "atm_pe": {"signal_type": "BEARISH", "price": 162.25, "signal_time": "2026-12-07T14:45:00+05:30"},
        },
    }
    analysis = build_daily_analysis(document)
    assert analysis["atm_ce_symbol"] == "NIFTY 25800 CE 10 DEC 26"
    assert analysis["atm_pe_symbol"] == "NIFTY 25800 PE 10 DEC 26"
    assert analysis["nifty_time"] == "2026-12-07T14:46:00+05:30"


def test_late_backfill_uses_selected_symbol_and_matching_daily_metadata():
    late_document = {
        "result": {
            "signals": {
                "INDEX": {"signal_type": "BULLISH", "price": 25759.05, "time": "2026-12-07T14:46:00+05:30"},
                "CE": {"signal_type": "BULLISH", "price": 41.55, "time": "2026-12-07T14:44:00+05:30"},
                "PE": {"signal_type": "BEARISH", "price": 162.25, "time": "2026-12-07T14:45:00+05:30"},
            },
            "snapshot": {
                "underlying_symbol": "NIFTY",
                "atm_strike": 25800,
                "expiry": "2026-12-10",
            },
            "decision": {
                "side": "CE",
                "contract_symbol": "NIFTY 25800 CE 10 DEC 26",
            },
        },
    }
    daily_document = {
        "market_snapshot": {
            "underlying": "NIFTY",
            "contracts": {
                "CE": {"contract": {"trading_symbol": "NIFTY 25800 CE 10 DEC 26", "strike_price": 25800, "expiry": "2026-12-10"}},
                "PE": {"contract": {"trading_symbol": "NIFTY 25800 PE 10 DEC 26", "strike_price": 25800, "expiry": "2026-12-10"}},
            },
        },
    }
    analysis = build_late_analysis(late_document, daily_document)
    assert analysis["atm_ce_symbol"] == "NIFTY 25800 CE 10 DEC 26"
    assert analysis["atm_pe_symbol"] == "NIFTY 25800 PE 10 DEC 26"


def test_late_backfill_does_not_invent_missing_full_option_symbol():
    late_document = {
        "result": {
            "signals": {"INDEX": {}, "CE": {}, "PE": {}},
            "snapshot": {"underlying_symbol": "NIFTY", "atm_strike": 25800, "expiry": "2026-12-10"},
            "decision": {"side": None, "contract_symbol": None},
        },
    }
    analysis = build_late_analysis(late_document)
    assert analysis["atm_ce_symbol"] is None
    assert analysis["atm_pe_symbol"] is None
