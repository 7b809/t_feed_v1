"""Per-index collection and analysis orchestration."""
import json
import re
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from adapter import build_compact_snapshot, fetch_raw_chain, is_quiet_tick
from agy_analyzer import analyze_with_agy, sanitize_analysis
from config import settings
from core.logger import get_logger

IST = ZoneInfo("Asia/Kolkata")
ROOT_DIR = Path(__file__).resolve().parent
DATA_DIR = ROOT_DIR / "data"
LATEST_FILE = DATA_DIR / "latest_record.json"
logger = get_logger(__name__)


def _is_market_open(now_ist: datetime) -> bool:
    if not settings.enable_market_hours_gate:
        return True
    if now_ist.weekday() >= 5:
        return False
    current = (now_ist.hour, now_ist.minute)
    return settings.market_open <= current <= settings.market_close


def _index_slug(index_name: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "_", index_name.lower()).strip("_") or "index"


def _latest_path(index_name: str) -> Path:
    return LATEST_FILE if index_name.upper() == "NIFTY" else DATA_DIR / f"latest_record_{_index_slug(index_name)}.json"


def _history_path(now_ist: datetime, index_name: str = "NIFTY") -> Path:
    if index_name.upper() == "NIFTY":
        return DATA_DIR / f"history_{now_ist.strftime('%Y-%m-%d')}.jsonl"
    return DATA_DIR / f"history_{_index_slug(index_name)}_{now_ist.strftime('%Y-%m-%d')}.jsonl"


def run_once(
    force_agy: bool = False,
    verbose: bool = False,
    index_name: str = "NIFTY",
    instrument_key: str | None = None,
) -> dict:
    """Collect and analyze one index, persisting its record independently."""
    index_name = index_name.strip().upper()
    instrument_key = instrument_key or (settings.index_instrument_keys or {}).get(index_name)
    if not instrument_key and index_name == "NIFTY":
        instrument_key = settings.instrument_key
    if not instrument_key:
        raise ValueError(f"No Upstox instrument key is configured for index {index_name}")

    latest_file = _latest_path(index_name)
    now_ist = datetime.now(IST)
    previous_record = None
    if latest_file.exists():
        try:
            previous_record = json.loads(latest_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("[%s] Previous record could not be read; treating this as first tick", index_name)

    raw = fetch_raw_chain(instrument_key=instrument_key)
    snapshot = build_compact_snapshot(raw, index_name=index_name)
    previous_snapshot = previous_record.get("snapshot") if isinstance(previous_record, dict) else None
    quiet = is_quiet_tick(previous_snapshot, snapshot)

    if snapshot.get("status") != "ok":
        analysis = {"skipped": "data_unavailable", "error": snapshot.get("error")}
    elif quiet and not force_agy and not verbose and previous_record and previous_record.get("analysis"):
        previous_analysis = previous_record.get("analysis")
        if isinstance(previous_analysis, dict) and previous_analysis.get("skipped") == "quiet_tick":
            previous_analysis = previous_analysis.get("previous_analysis") or {}
        analysis = {
            "skipped": "quiet_tick",
            "reused_from_ts": previous_record.get("snapshot", {}).get("ts_ist"),
            "previous_analysis": sanitize_analysis(previous_analysis, snapshot, verbose=False),
        }
        logger.debug("[%s] Quiet tick; reusing previous sanitized analysis", index_name)
    else:
        analysis = analyze_with_agy(snapshot, verbose=verbose)

    record = {
        "index": index_name,
        "instrument_key": instrument_key,
        "status": "success" if snapshot.get("status") == "ok" else "error",
        "ts_ist": snapshot["ts_ist"],
        "quiet_tick": quiet,
        "snapshot": snapshot,
        "analysis": analysis,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary_file = latest_file.with_suffix(".json.tmp")
    temporary_file.write_text(json.dumps(record, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    temporary_file.replace(latest_file)
    with _history_path(now_ist, index_name).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    logger.info("[%s] Cycle completed: spot=%s status=%s quiet_tick=%s",
                index_name, snapshot.get("spot"),
                analysis.get("market_bias") or analysis.get("skipped") or analysis.get("error") or "analyzed",
                quiet)
    return record


def run_agy_test(verbose: bool = False) -> dict:
    """Retain the existing one-shot NIFTY AGY test command."""
    logger.info("Starting one-time AGY test: instrument=%s strike_range=%s verbose=%s",
                settings.instrument_key, settings.strike_range, verbose)
    try:
        raw = fetch_raw_chain()
        snapshot = build_compact_snapshot(raw)
    except Exception as exc:
        logger.exception("One-time AGY test could not collect market data")
        return {"mode": "agy_test", "status": "error",
                "error": f"market_data_collection_failed: {type(exc).__name__}: {exc}", "analysis": None}
    if snapshot.get("status") != "ok":
        logger.error("One-time AGY test stopped: market data unavailable")
        return {"mode": "agy_test", "status": "error", "snapshot": snapshot,
                "analysis": {"skipped": "data_unavailable", "error": snapshot.get("error")}}
    logger.info("Current option-chain snapshot ready: spot=%s expiry=%s strikes=%s",
                snapshot.get("spot"), snapshot.get("expiry"), snapshot.get("option_chain_count"))
    analysis = analyze_with_agy(snapshot, verbose=verbose)
    result = {"mode": "agy_test", "status": "ok" if not analysis.get("error") else "analysis_error",
              "ts_ist": snapshot.get("ts_ist"), "snapshot": snapshot, "analysis": analysis}
    logger.info("One-time AGY test completed with status=%s", result["status"])
    return result


def run_interval_loop(verbose: bool = False) -> None:
    """Legacy single-index CLI loop retained for existing command-line workflows."""
    logger.info("Starting legacy watcher: interval=%ss instrument=%s verbose=%s",
                settings.interval_seconds, settings.instrument_key, verbose)
    while True:
        if _is_market_open(datetime.now(IST)):
            try:
                run_once(force_agy=False, verbose=verbose)
            except Exception:
                logger.exception("Legacy watcher cycle failed")
        else:
            logger.debug("Outside configured market-hours gate; waiting")
        time.sleep(settings.interval_seconds)
