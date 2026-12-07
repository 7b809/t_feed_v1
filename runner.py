"""Interval orchestration for option-chain collection and analysis."""
import json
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


def _history_path(now_ist: datetime) -> Path:
    return DATA_DIR / f"history_{now_ist.strftime('%Y-%m-%d')}.jsonl"


def run_once(force_agy: bool = False, verbose: bool = False) -> dict:
    now_ist = datetime.now(IST)
    previous_record = None
    if LATEST_FILE.exists():
        try:
            previous_record = json.loads(LATEST_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("Previous latest-record file could not be read; treating this as the first tick")

    raw = fetch_raw_chain()
    snapshot = build_compact_snapshot(raw)
    previous_snapshot = (
        previous_record.get("snapshot") if isinstance(previous_record, dict) else None
    )
    quiet = is_quiet_tick(previous_snapshot, snapshot)

    if snapshot.get("status") != "ok":
        analysis = {"skipped": "data_unavailable", "error": snapshot.get("error")}
    elif quiet and not force_agy and not verbose and previous_record and previous_record.get("analysis"):
        analysis = {
            "skipped": "quiet_tick",
            "reused_from_ts": previous_record.get("snapshot", {}).get("ts_ist"),
            "previous_analysis": sanitize_analysis(
                previous_record.get("analysis"), snapshot, verbose=False
            ),
        }
        logger.debug("Quiet market tick; reusing the previous sanitized analysis")
    else:
        # Verbose mode always requests a fresh detailed AGY response rather than
        # reusing an earlier concise analysis from a quiet market tick.
        analysis = analyze_with_agy(snapshot, verbose=verbose)

    record = {
        "ts_ist": snapshot["ts_ist"],
        "quiet_tick": quiet,
        "snapshot": snapshot,
        "analysis": analysis,
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    temporary_file = LATEST_FILE.with_suffix(".json.tmp")
    temporary_file.write_text(
        json.dumps(record, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    temporary_file.replace(LATEST_FILE)
    with _history_path(now_ist).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    logger.info(
        "Cycle completed: spot=%s status=%s quiet_tick=%s",
        snapshot.get("spot"),
        analysis.get("market_bias") or analysis.get("skipped") or analysis.get("error") or "analyzed",
        quiet,
    )
    return record


def run_agy_test(verbose: bool = False) -> dict:
    """Fetch current market data and invoke AGY once without watcher persistence."""
    logger.info(
        "Starting one-time AGY test: instrument=%s strike_range=%s verbose=%s",
        settings.instrument_key,
        settings.strike_range,
        verbose,
    )

    try:
        raw = fetch_raw_chain()
        snapshot = build_compact_snapshot(raw)
    except Exception as exc:
        logger.exception("One-time AGY test could not collect market data")
        return {
            "mode": "agy_test",
            "status": "error",
            "error": f"market_data_collection_failed: {type(exc).__name__}: {exc}",
            "analysis": None,
        }

    if snapshot.get("status") != "ok":
        logger.error("One-time AGY test stopped: market data unavailable")
        return {
            "mode": "agy_test",
            "status": "error",
            "snapshot": snapshot,
            "analysis": {
                "skipped": "data_unavailable",
                "error": snapshot.get("error"),
            },
        }

    logger.info(
        "Current option-chain snapshot ready: spot=%s expiry=%s strikes=%s",
        snapshot.get("spot"),
        snapshot.get("expiry"),
        snapshot.get("option_chain_count"),
    )
    analysis = analyze_with_agy(snapshot, verbose=verbose)
    result = {
        "mode": "agy_test",
        "status": "ok" if not analysis.get("error") else "analysis_error",
        "ts_ist": snapshot.get("ts_ist"),
        "snapshot": snapshot,
        "analysis": analysis,
    }
    logger.info("One-time AGY test completed with status=%s", result["status"])
    return result


def run_interval_loop(verbose: bool = False) -> None:
    logger.info(
        "Starting watcher: interval=%ss strike_range=%s instrument=%s verbose=%s",
        settings.interval_seconds,
        settings.strike_range,
        settings.instrument_key,
        verbose,
    )
    while True:
        now_ist = datetime.now(IST)
        if _is_market_open(now_ist):
            try:
                run_once(force_agy=False, verbose=verbose)
            except Exception:
                logger.exception("Watcher cycle failed")
        else:
            logger.debug("Outside configured market-hours gate; waiting")
        time.sleep(settings.interval_seconds)
