import json
from datetime import datetime, timezone

import pytest

from services.tradingview_webhook_service import (
    TradingViewWebhookService, WebhookValidationError, normalize_payload,
)


class FakeCollection:
    def __init__(self):
        self.docs = {}

    def update_one(self, query, update, upsert=False):
        date = query["_id"]
        doc = self.docs.get(date)
        if doc is None and upsert:
            doc = {"_id": date}
            self.docs[date] = doc
            doc.update(update.get("$setOnInsert", {}))
        if doc is None or "$push" not in update:
            return
        for filter_path, condition in query.items():
            if filter_path == "_id" or not isinstance(condition, dict) or "$ne" not in condition:
                continue
            current = doc
            for part in filter_path.split("."):
                current = current.get(part) if isinstance(current, dict) else None
            if isinstance(current, list) and condition["$ne"] in current:
                return
        for dotted_path, value in update["$push"].items():
            parts = dotted_path.split(".")
            target = doc
            for part in parts[:-1]:
                target = target.setdefault(part, {})
            values = target.setdefault(parts[-1], [])
            if value not in values:
                values.append(value)

    def find_one(self, query, projection=None):
        doc = self.docs.get(query["_id"])
        if not doc:
            return None
        for key, expected in query.items():
            if key == "_id":
                continue
            parts = key.split(".")
            value = doc
            for part in parts:
                if isinstance(value, dict):
                    value = value.get(part)
                elif isinstance(value, list):
                    value = [item.get(part) for item in value if isinstance(item, dict)]
                else:
                    value = None
            if isinstance(value, list):
                if expected not in value:
                    return None
            elif value != expected:
                return None
        return {"_id": query["_id"]}


class FakeDB:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, FakeCollection())


@pytest.fixture
def service(tmp_path):
    return TradingViewWebhookService(db=FakeDB(), storage_dir=tmp_path)


@pytest.fixture
def supertrend_payload():
    return {
        "webhook_type": "supertrend_webhook", "tag_id": "20261220-092015-26000CE-01",
        "signal_event": "26000_CE_120_105", "is_shock": False, "is_valid": "yes",
        "meta": {"date": "2026-12-20", "datetime_ist": "2026-12-20 09:20:15 IST",
                 "strike": 26000, "option_side": "CE", "entry_price": 105.0},
    }


def test_normalizes_supertrend_and_uses_meta_date(supertrend_payload):
    event = normalize_payload(supertrend_payload)
    assert event["event_type"] == "supertrend"
    assert event["date"] == "2026-12-20"
    assert event["tag_id"] == supertrend_payload["tag_id"]
    assert event["normalized"]["meta"]["strike"] == 26000


def test_normalizes_xm_levels_and_splits_targets():
    payload = {
        "webhook_type": "xm_levels_webhook", "tag_id": "20261220-092015-26000CE-01",
        "signal_event": "26000_CE_120_105", "TARGET_LEVELS": "140_160_180",
        "STOPLOSS": "90", "is_shock": False, "is_valid": "yes",
        "meta": {"date": "2026-12-20", "xm_entry_exact": 110.5},
    }
    event = normalize_payload(payload)
    assert event["event_type"] == "xm_levels"
    assert event["normalized"]["target_levels"] == ["140", "160", "180"]
    assert event["normalized"]["stoploss"] == "90"


def test_normalizes_legacy_exit_and_derives_date_from_tag():
    payload = {"tagid": "20261220-092015-26000CE-01", "eventid": "26000_CE_120_105",
               "target": 160, "exit": True}
    event = normalize_payload(payload)
    assert event["event_type"] == "exit"
    assert event["date"] == "2026-12-20"
    assert event["normalized"]["target"] == 160


def test_rejects_unknown_and_malformed_supported_payloads():
    with pytest.raises(WebhookValidationError):
        normalize_payload({"hello": "world"})
    with pytest.raises(WebhookValidationError):
        normalize_payload({"webhook_type": "supertrend_webhook", "tag_id": "bad"})


def test_ingest_writes_one_daily_document_and_appends_different_events(service, supertrend_payload):
    first = service.ingest(supertrend_payload)
    xm = {"webhook_type": "xm_levels_webhook", "tag_id": supertrend_payload["tag_id"],
          "signal_event": "26000_CE_120_105", "TARGET_LEVELS": "140_160_180",
          "STOPLOSS": "90", "meta": {"date": "2026-12-20"}}
    second = service.ingest(xm)
    assert first["status"] == second["status"] == "processed"
    doc = service.db["webhook_events"].docs["2026-12-20"]
    signal = doc["signals"][supertrend_payload["tag_id"]]
    assert len(signal["events"]) == 2
    assert {e["event_type"] for e in signal["events"]} == {"supertrend", "xm_levels"}
    local = json.loads((service.storage_dir / "tradingview_webhooks" / "2026-12-20.json").read_text())
    assert len(local["signals"][supertrend_payload["tag_id"]]["events"]) == 2


def test_duplicate_payload_is_idempotent(service, supertrend_payload):
    first = service.ingest(supertrend_payload)
    second = service.ingest(supertrend_payload)
    assert first["event_id"] == second["event_id"]
    assert len(service.db["webhook_events"].docs["2026-12-20"]["signals"][supertrend_payload["tag_id"]]["events"]) == 1
    local = json.loads((service.storage_dir / "tradingview_webhooks" / "2026-12-20.json").read_text())
    assert len(local["signals"][supertrend_payload["tag_id"]]["events"]) == 1


def test_unprocessable_payload_goes_to_separate_collection_and_folder(service):
    result = service.ingest({"unknown_event": True, "tag_id": "20261220-092015-26000CE-01"})
    assert result["status"] == "unprocessed"
    assert "unsupported" in result["reason"]
    assert "2026-12-20" in service.db["webhook_unprocessed_events"].docs
    path = service.storage_dir / "tradingview_webhooks" / "unprocessed" / "2026-12-20.json"
    assert path.exists()
    assert len(json.loads(path.read_text())["events"]) == 1


def test_multiple_exit_events_are_appended_for_same_tag(service):
    tag = "20261220-092015-26000CE-01"
    service.ingest({"tagid": tag, "eventid": "evt-1", "target": 140, "exit": True})
    service.ingest({"tagid": tag, "eventid": "evt-2", "target": 160, "exit": True})
    events = service.db["webhook_events"].docs["2026-12-20"]["signals"][tag]["events"]
    assert len(events) == 2
    assert {event["normalized"]["target"] for event in events} == {140, 160}


def test_invalid_xm_target_string_is_quarantined(service):
    result = service.ingest({"webhook_type": "xm_levels_webhook", "tag_id": "20261220-092015-26000CE-01",
                             "signal_event": "x", "TARGET_LEVELS": "100_120", "STOPLOSS": "80"})
    assert result["status"] == "unprocessed"


def test_missing_meta_and_unusable_tag_date_falls_back_to_received_date():
    fixed = datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc)
    payload = {"tagid": "custom-tag-01", "eventid": "evt", "target": 100, "exit": True}
    assert normalize_payload(payload, received_at=fixed)["date"] == "2026-12-20"


def test_local_archive_survives_mongodb_failure(tmp_path, supertrend_payload):
    class BrokenDB:
        def __getitem__(self, name):
            raise RuntimeError("database unavailable")

    from services.tradingview_webhook_service import WebhookStorageError
    service = TradingViewWebhookService(db=BrokenDB(), storage_dir=tmp_path)
    with pytest.raises(WebhookStorageError):
        service.ingest(supertrend_payload)
    path = tmp_path / "tradingview_webhooks" / "2026-12-20.json"
    assert path.exists()
    assert len(json.loads(path.read_text())["signals"][supertrend_payload["tag_id"]]["events"]) == 1



def pair_monitor_payload(is_valid="yes"):
    return {
        "date": "2026-12-21",
        "datetime_ist": "2026-12-21 09:20:15 IST",
        "nifty_ltp": 26100.5,
        "strike": 26000 if is_valid == "yes" else None,
        "ce_symbol": "NSE:NIFTY261222C26000" if is_valid == "yes" else None,
        "pe_symbol": "NSE:NIFTY261222P26000" if is_valid == "yes" else None,
        "ce_signal": "BUY" if is_valid == "yes" else None,
        "pe_signal": "SELL" if is_valid == "yes" else None,
        "pair": "CE_BUY+PE_SELL" if is_valid == "yes" else None,
        "ce_ltp": 120.5 if is_valid == "yes" else None,
        "pe_ltp": 110.5 if is_valid == "yes" else None,
        "confirmed_price": 120.5 if is_valid == "yes" else None,
        "entry_price": 105.5 if is_valid == "yes" else None,
        "entry_hit_ist": None,
        "is_valid": is_valid,
    }


def test_normalizes_new_pair_monitor_signal_without_changing_legacy_shapes():
    event = normalize_payload(pair_monitor_payload())
    assert event["event_type"] == "pair_monitor_signal"
    assert event["tag_id"] == "20261221-092015-26000-CE_BUY_PE_SELL"
    assert event["date"] == "2026-12-21"
    assert event["normalized"]["ce_signal"] == "BUY"
    assert event["normalized"]["pe_signal"] == "SELL"
    assert event["normalized"]["entry_hit_ist"] is None
    assert event["normalized"]["calculated_target"] == 145.5
    assert event["payload"]["pair"] == "CE_BUY+PE_SELL"


@pytest.mark.parametrize(
    ("entry_price", "expected_target"),
    [
        (105.5, 145.5),
        (120.0, 160.0),
        (120.01, 170.01),
        (200.0, 250.0),
        (200.01, 260.01),
        (None, None),
        ("105.5", 145.5),
    ],
)
def test_pair_monitor_calculated_target_matches_pine_thresholds(entry_price, expected_target):
    payload = pair_monitor_payload()
    payload["entry_price"] = entry_price

    event = normalize_payload(payload)

    assert event["normalized"]["calculated_target"] == expected_target


def test_pair_monitor_calculated_target_is_saved_in_mongodb_and_local_archive(service):
    payload = pair_monitor_payload()
    payload["entry_price"] = 105.5

    result = service.ingest(payload)

    mongo_doc = service.db["webhook_events"].docs["2026-12-21"]
    mongo_event = mongo_doc["signals"][result["tag_id"]]["events"][0]
    assert mongo_event["normalized"]["entry_price"] == 105.5
    assert mongo_event["normalized"]["calculated_target"] == 145.5

    local_path = service.storage_dir / "tradingview_webhooks" / "2026-12-21.json"
    local_doc = json.loads(local_path.read_text())
    local_event = local_doc["signals"][result["tag_id"]]["events"][0]
    assert local_event["normalized"]["calculated_target"] == 145.5


def test_pair_monitor_rejects_non_numeric_or_non_finite_entry_price():
    for invalid_price in ("not-a-price", float("nan"), float("inf"), True):
        payload = pair_monitor_payload()
        payload["entry_price"] = invalid_price
        with pytest.raises(WebhookValidationError):
            normalize_payload(payload)


def test_pair_monitor_no_match_is_processed_as_daily_event(service):
    payload = pair_monitor_payload("no")
    result = service.ingest(payload)
    assert result["status"] == "processed"
    assert result["event_type"] == "pair_monitor_no_match"
    assert result["tag_id"] is None
    doc = service.db["webhook_events"].docs["2026-12-21"]
    assert len(doc["events"]) == 1
    assert doc["events"][0]["normalized"]["is_valid"] == "no"
    assert "signals" in doc


def test_pair_monitor_signal_duplicate_is_idempotent(service):
    payload = pair_monitor_payload()
    first = service.ingest(payload)
    second = service.ingest(payload)
    assert first["event_id"] == second["event_id"]
    doc = service.db["webhook_events"].docs["2026-12-21"]
    assert len(doc["signals"][first["tag_id"]]["events"]) == 1


def test_pair_monitor_rejects_invalid_validity_or_missing_signal_fields():
    payload = pair_monitor_payload()
    payload["is_valid"] = "maybe"
    with pytest.raises(WebhookValidationError):
        normalize_payload(payload)
    payload = pair_monitor_payload()
    payload["strike"] = None
    with pytest.raises(WebhookValidationError):
        normalize_payload(payload)
