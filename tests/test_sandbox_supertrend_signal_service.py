from __future__ import annotations

import json

from sandbox_services.supertrend_signal_service import SandboxSupertrendSignalService


def _record():
    return {
        "trade_date_ist": "2026-11-27",
        "isolation_created_at": "2026-11-27T09:30:40+05:30",
        "isolation_id": "2026-11-27__NSE_FO|111",
        "instrument_key": "NSE_FO|111",
        "trading_symbol": "NIFTY 26000 CE",
        "option_type": "CE",
        "strike": 26000,
        "expiry": "2026-12-03",
        "opposite_leg": {
            "instrument_key": "NSE_FO|222",
            "trading_symbol": "NIFTY 26000 PE",
            "option_type": "PE",
            "strike": 26000,
            "expiry": "2026-12-03",
        },
    }


def _snap(key, interval, signals):
    return {
        "instrument_key": key,
        "interval": interval,
        "today_ist_date": "2026-11-27",
        "signals": signals,
        "snapshot_updated_at_ist": "2026-11-27T09:31:05+05:30",
    }


def test_first_bullish_signal_targets_its_own_instrument_and_saves_once(tmp_path, monkeypatch):
    service = SandboxSupertrendSignalService(root=tmp_path)
    notified = []
    monkeypatch.setattr(service, "_notify", lambda document: notified.append(document) or True)

    record = _record()
    snapshots = {
        "isolated": _snap("NSE_FO|111", "1m", [{
            "signal": "buy",
            "confirmed_time": "2026-11-27T09:31:00+05:30",
            "confirmed_time_price": 260.5,
        }]),
        "opposite": _snap("NSE_FO|222", "1m", [{
            "signal": "sell",
            "confirmed_time": "2026-11-27T09:31:00+05:30",
            "confirmed_time_price": 150.0,
        }]),
    }
    pivot_path = (
        tmp_path / "pivots" / "20261127" / "isolated"
        / "NSE_FO_111" / "pivot_levels_1m.json"
    )
    pivot_path.parent.mkdir(parents=True)
    pivot_path.write_text(json.dumps({
        "source_candle_timestamp": "2026-11-27T09:29:00+05:30",
        "levels": {"S1": 230.0, "S2": 200.0, "S3": 170.0},
    }), encoding="utf-8")

    result = service.process_snapshots(
        record, "1m", snapshots,
        ltp_provider=lambda key: {
            "ltp": 250.0 if key == "NSE_FO|111" else 120.0,
            "stale": False,
            "age_seconds": 1,
            "received_at": "2026-11-27T09:31:06+05:30",
        },
    )
    assert result["state"] == "processed"
    assert result["target_instrument_key"] == "NSE_FO|111"
    assert result["notification_sent"] is True
    assert len(notified) == 1

    saved = json.loads((tmp_path / "sandbox_services" / "20261127" /
                        "2026-11-27__NSE_FO_111_1m.json").read_text())
    assert saved["first_signal"]["signal"] == "buy"
    assert saved["first_signal"]["eligible_for_isolation"] is True
    assert "after the isolation-touch minute" in saved["first_signal"]["eligibility_reason"]
    assert saved["signal_selection"]["isolation_time_ist"] == "2026-11-27T09:30:40+05:30"
    assert saved["target"]["entry_price"] == 250.0
    assert saved["market_prices"]["isolated"]["ltp"] == 250.0
    assert saved["market_prices"]["opposite"]["ltp"] == 120.0
    assert saved["market_prices"]["isolated"]["stale"] is False
    assert saved["market_prices"]["opposite"]["stale"] is False
    assert saved["calculation"]["target_price"] == 310.0
    assert saved["calculation"]["stop_loss"] == 175.0
    assert saved["execution"]["order_placed"] is False

    again = service.process_snapshots(record, "1m", snapshots, ltp_provider=lambda key: 250.0)
    assert again["state"] == "already_processed"
    assert len(notified) == 1


def test_first_bearish_signal_targets_opposite_instrument(tmp_path, monkeypatch):
    service = SandboxSupertrendSignalService(root=tmp_path)
    monkeypatch.setattr(service, "_notify", lambda document: False)
    record = _record()
    snapshots = {
        "isolated": _snap("NSE_FO|111", "15m", [{
            "signal": "sell",
            "confirmed_time": "2026-11-27T09:31:00+05:30",
            "confirmed_time_price": 260.5,
        }]),
        "opposite": _snap("NSE_FO|222", "15m", []),
    }
    result = service.process_snapshots(
        record, "15m", snapshots,
        ltp_provider=lambda key: {"ltp": 150.0, "stale": False},
    )
    assert result["state"] == "processed"
    assert result["target_instrument_key"] == "NSE_FO|222"


def test_signal_before_isolation_minute_is_ignored(tmp_path, monkeypatch):
    service = SandboxSupertrendSignalService(root=tmp_path)
    monkeypatch.setattr(service, "_notify", lambda document: False)
    record = _record()
    snapshots = {
        "isolated": _snap("NSE_FO|111", "1m", [{
            "signal": "sell", "confirmed_time": "2026-11-27T09:31:00+05:30",
            "confirmed_time_price": 250,
        }]),
        "opposite": _snap("NSE_FO|222", "1m", [{
            "signal": "sell", "confirmed_time": "2026-11-27T09:29:00+05:30",
            "confirmed_time_price": 120,
        }]),
    }
    result = service.process_snapshots(
        record, "1m", snapshots,
        ltp_provider=lambda key: {"ltp": 120.0, "stale": False},
    )
    assert result["state"] == "processed"
    assert result["target_instrument_key"] == "NSE_FO|222"
    saved_path = (
        tmp_path / "sandbox_services" / "20261127"
        / "2026-11-27__NSE_FO_111_1m.json"
    )
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    assert saved["signal_source"]["leg_role"] == "isolated"
    assert saved["signal_selection"]["ignored_pre_isolation_signal_count"] == 1


def test_index_isolation_allows_same_minute_signal(tmp_path, monkeypatch):
    service = SandboxSupertrendSignalService(root=tmp_path)
    monkeypatch.setattr(service, "_notify", lambda document: False)
    record = _record()
    record["isolation_touch_time"] = "2026-11-27T09:30:40+05:30"
    snapshots = {
        "isolated": _snap("NSE_FO|111", "1m", [{
            "signal": "buy",
            "confirmed_time": "2026-11-27T09:30:15+05:30",
            "confirmed_time_price": 260.5,
            "received_at_ist": "2026-11-27T09:30:42+05:30",
        }]),
        "opposite": _snap("NSE_FO|222", "1m", []),
    }

    result = service.process_snapshots(
        record, "1m", snapshots,
        ltp_provider=lambda key: {"ltp": 250.0, "stale": False},
    )

    assert result["state"] == "processed"
    assert result["target_instrument_key"] == "NSE_FO|111"
    saved_path = (
        tmp_path / "sandbox_services" / "20261127"
        / "2026-11-27__NSE_FO_111_1m.json"
    )
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    assert saved["first_signal"]["eligible_for_isolation"] is True
    assert saved["first_signal"]["signal_minute_ist"] == "2026-11-27T09:30:00+05:30"
    assert "same-minute signals are allowed" in saved["first_signal"]["eligibility_reason"]
    assert saved["signal_selection"]["isolation_trigger_type"] == "main_index"
    assert saved["signal_selection"]["eligibility_boundary"] == "at_or_after_isolation_touch_minute"


def test_option_trigger_isolation_requires_a_later_candle_minute(tmp_path, monkeypatch):
    service = SandboxSupertrendSignalService(root=tmp_path)
    monkeypatch.setattr(service, "_notify", lambda document: False)
    record = _record()
    record["trigger_instrument_key"] = "NSE_FO|42754"
    record["trigger_source"] = "nifty_option_pivot"
    record["isolation_touch_time"] = "2026-11-27T09:30:23.203249+05:30"
    record["isolation_created_at"] = "2026-11-27T09:30:23.664980+05:30"
    snapshots = {
        "isolated": _snap("NSE_FO|111", "1m", [
            {"signal": "buy", "confirmed_time": "2026-11-27T09:30:59+05:30",
             "confirmed_time_price": 260.5},
            {"signal": "buy", "confirmed_time": "2026-11-27T09:31:00+05:30",
             "confirmed_time_price": 261.0},
        ]),
        "opposite": _snap("NSE_FO|222", "1m", []),
    }
    result = service.process_snapshots(
        record, "1m", snapshots,
        ltp_provider=lambda key: {"ltp": 250.0, "stale": False},
    )
    assert result["state"] == "processed"
    saved_path = (
        tmp_path / "sandbox_services" / "20261127"
        / "2026-11-27__NSE_FO_111_1m.json"
    )
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    assert saved["first_signal"]["confirmed_time"] == "2026-11-27T09:31:00+05:30"
    assert saved["first_signal"]["eligible_for_isolation"] is True
    assert saved["signal_selection"]["ignored_pre_isolation_signal_count"] == 1
    assert saved["signal_selection"]["ignored_signals"][0]["confirmed_time"] == "2026-11-27T09:30:59+05:30"
    assert saved["signal_selection"]["isolation_time_ist"] == "2026-11-27T09:30:23.203249+05:30"
    assert saved["signal_selection"]["isolation_trigger_type"] == "option_instrument"
    assert saved["signal_selection"]["eligibility_boundary"] == "strictly_after_isolation_touch_minute"


def test_pending_signal_revalidation_uses_trigger_specific_boundary(tmp_path, monkeypatch):
    # Main-index isolation keeps a pending signal from the isolation minute.
    index_root = tmp_path / "index"
    index_service = SandboxSupertrendSignalService(root=index_root)
    monkeypatch.setattr(index_service, "_notify", lambda document: False)
    index_record = _record()
    index_record["isolation_touch_time"] = "2026-11-27T09:30:40+05:30"
    index_output = index_service._output_path(
        "2026-11-27", index_record["isolation_id"], "1m"
    )
    index_pending = index_output.with_suffix(".pending.json")
    index_service._atomic_write(index_pending, {
        "first_signal": {
            "signal": "buy",
            "confirmed_time": "2026-11-27T09:30:15+05:30",
            "source_leg_role": "isolated",
            "eligible_for_isolation": True,
        },
        "signal_selection": {"isolation_trigger_type": "main_index"},
    })
    empty_snapshots = {
        "isolated": _snap("NSE_FO|111", "1m", []),
        "opposite": _snap("NSE_FO|222", "1m", []),
    }
    index_result = index_service.process_snapshots(
        index_record, "1m", empty_snapshots,
        ltp_provider=lambda key: {"ltp": 250.0, "stale": False},
    )
    assert index_result["state"] == "processed"
    assert not index_pending.exists()

    # Option-based isolation discards a pending signal from the isolation minute.
    option_root = tmp_path / "option"
    option_service = SandboxSupertrendSignalService(root=option_root)
    option_record = _record()
    option_record["trigger_instrument_key"] = "NSE_FO|42754"
    option_record["isolation_touch_time"] = "2026-11-27T09:30:23+05:30"
    option_output = option_service._output_path(
        "2026-11-27", option_record["isolation_id"], "1m"
    )
    option_pending = option_output.with_suffix(".pending.json")
    option_service._atomic_write(option_pending, {
        "first_signal": {
            "signal": "buy",
            "confirmed_time": "2026-11-27T09:30:59+05:30",
            "source_leg_role": "isolated",
            "eligible_for_isolation": True,
        },
        "signal_selection": {"isolation_trigger_type": "option_instrument"},
    })
    option_result = option_service.process_snapshots(
        option_record, "1m", empty_snapshots,
        ltp_provider=lambda key: {"ltp": 250.0, "stale": False},
    )
    assert option_result["state"] == "waiting_for_first_signal"
    assert not option_pending.exists()


def test_same_confirmation_time_uses_first_websocket_arrival(tmp_path, monkeypatch):
    service = SandboxSupertrendSignalService(root=tmp_path)
    monkeypatch.setattr(service, "_notify", lambda document: False)
    record = _record()
    snapshots = {
        "isolated": _snap("NSE_FO|111", "1m", [{
            "signal": "sell",
            "confirmed_time": "2026-11-27T09:31:00+05:30",
            "confirmed_time_price": 250.0,
            "received_at_ist": "2026-11-27T09:31:03+05:30",
        }]),
        "opposite": _snap("NSE_FO|222", "1m", [{
            "signal": "buy",
            "confirmed_time": "2026-11-27T09:31:00+05:30",
            "confirmed_time_price": 120.0,
            "received_at_ist": "2026-11-27T09:31:02+05:30",
        }]),
    }
    result = service.process_snapshots(
        record, "1m", snapshots,
        ltp_provider=lambda key: {"ltp": 120.0, "stale": False},
    )
    assert result["state"] == "processed"
    # The first eligible signal came from the opposite snapshot and was BUY;
    # the strategy still selects the isolated leg for a bullish signal.
    assert result["target_instrument_key"] == "NSE_FO|111"
    saved_path = (
        tmp_path / "sandbox_services" / "20261127"
        / "2026-11-27__NSE_FO_111_1m.json"
    )
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    assert saved["signal_source"]["leg_role"] == "opposite"
    assert saved["target"]["leg_role"] == "isolated"


def test_only_signals_from_before_isolation_minute_are_waiting(tmp_path):
    service = SandboxSupertrendSignalService(root=tmp_path)
    record = _record()
    snapshots = {
        "isolated": _snap("NSE_FO|111", "15m", [{
            "signal": "buy",
            "confirmed_time": "2026-11-27T09:29:59+05:30",
            "confirmed_time_price": 260.5,
        }]),
        "opposite": _snap("NSE_FO|222", "15m", []),
    }
    result = service.process_snapshots(
        record, "15m", snapshots, ltp_provider=lambda key: {"ltp": 250.0, "stale": False}
    )
    assert result["state"] == "waiting_for_first_signal"
    assert result["ignored_pre_isolation_signal_count"] == 1


def test_first_eligible_signal_stays_locked_while_waiting_for_live_price(tmp_path, monkeypatch):
    service = SandboxSupertrendSignalService(root=tmp_path)
    monkeypatch.setattr(service, "_notify", lambda document: False)
    record = _record()
    initial = {
        "isolated": _snap("NSE_FO|111", "1m", [{
            "signal": "sell",
            "confirmed_time": "2026-11-27T09:31:10+05:30",
            "confirmed_time_price": 250.0,
            "received_at_ist": "2026-11-27T09:30:51+05:30",
        }]),
        "opposite": _snap("NSE_FO|222", "1m", []),
    }
    waiting = service.process_snapshots(
        record, "1m", initial,
        ltp_provider=lambda key: {
            "ltp": None, "stale": True, "reason": "no_tick_received"
        },
    )
    assert waiting["state"] == "waiting_for_live_entry_price"

    # A later-arriving event must not replace the already accepted first signal.
    updated = {
        "isolated": initial["isolated"],
        "opposite": _snap("NSE_FO|222", "1m", [{
            "signal": "sell",
            "confirmed_time": "2026-11-27T09:31:05+05:30",
            "confirmed_time_price": 120.0,
            "received_at_ist": "2026-11-27T09:30:55+05:30",
        }]),
    }
    result = service.process_snapshots(
        record, "1m", updated,
        ltp_provider=lambda key: {"ltp": 250.0, "stale": False},
    )
    assert result["state"] == "processed"
    assert result["target_instrument_key"] == "NSE_FO|222"



def test_group_notification_includes_live_ltp_for_both_option_legs(monkeypatch):
    from sandbox_services import supertrend_signal_service as module

    captured = {}
    monkeypatch.setattr(
        module,
        "send_isolation_notifications",
        lambda group, private: captured.update(group=group, private=private) or True,
    )
    service = SandboxSupertrendSignalService()
    document = {
        "interval": "1m",
        "first_signal": {
            "signal": "buy",
            "confirmed_time": "2026-11-27T09:31:00+05:30",
        },
        "signal_selection": {
            "isolation_time_ist": "2026-11-27T09:30:40+05:30",
            "eligible_signal_count": 1,
            "ignored_pre_isolation_signal_count": 0,
        },
        "signal_source": {"trading_symbol": "NIFTY 26000 CE"},
        "instruments": {
            "isolated": {
                "instrument_key": "NSE_FO|111",
                "trading_symbol": "NIFTY 26000 CE",
            },
            "opposite": {
                "instrument_key": "NSE_FO|222",
                "trading_symbol": "NIFTY 26000 PE",
            },
        },
        "market_prices": {
            "isolated": {"ltp": 250.0, "stale": False},
            "opposite": {"ltp": 120.5, "stale": True},
        },
        "target": {"leg_role": "isolated", "trading_symbol": "NIFTY 26000 CE"},
        "calculation": {
            "nearest_support": None,
            "stop_loss_basis": "30_percent_fallback_no_valid_support_below_entry",
            "target_offset": 40,
            "target_band": "entry <= 100",
        },
    }

    assert service._notify(document) is True
    group_message = captured["group"]
    assert "LTP:</b> ₹250.00" in group_message
    assert "LTP:</b> ₹120.50 (stale)" in group_message
    assert "NIFTY 26000 CE" in group_message
    assert "NIFTY 26000 PE" in group_message
