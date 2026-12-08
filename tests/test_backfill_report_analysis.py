from scripts.backfill_report_analysis import build_daily_analysis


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
