from datetime import date

from services import live_feed_archive_service as archive_module


def test_missing_initial_ltp_is_retryable_readiness(monkeypatch):
    service = archive_module.LiveFeedArchiveService()
    monkeypatch.setattr(
        archive_module.live_feed_service,
        "get_latest_ltp",
        lambda instrument_key: None,
    )

    result = service._select_one(
        "nifty",
        {
            "instrument_key": "NSE_INDEX|Nifty 50",
            "strike_range_points": 1000,
        },
        date.today().isoformat(),
    )

    assert result["underlying"] == "nifty"
    assert result["status"] == "waiting_for_ltp"
    assert result["reason"] == "waiting_for_first_live_tick"
