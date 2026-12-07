import json
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from adapter import build_compact_snapshot, fetch_raw_chain, is_quiet_tick
from agy_analyzer import analyze_with_agy
from config import settings

IST = ZoneInfo("Asia/Kolkata")
DATA_DIR = Path(__file__).resolve().parent / "data"
LATEST_FILE = DATA_DIR / "latest_record.json"


def _is_market_open(now_ist: datetime) -> bool:
    if not settings.enable_market_hours_gate:
        return True
    if now_ist.weekday() >= 5:
        return False
    cur = (now_ist.hour, now_ist.minute)
    return settings.market_open <= cur <= settings.market_close


def _history_path(now_ist: datetime) -> Path:
    return DATA_DIR / f"history_{now_ist.strftime('%Y-%m-%d')}.jsonl"


def run_once(force_agy: bool = False) -> dict:
    now_ist = datetime.now(IST)
    prev_record = None
    if LATEST_FILE.exists():
        try:
            prev_record = json.loads(LATEST_FILE.read_text(encoding="utf-8"))
        except Exception:
            prev_record = None

    raw = fetch_raw_chain()
    snap = build_compact_snapshot(raw)

    prev_snap = prev_record.get("snapshot") if isinstance(prev_record, dict) else None
    quiet = is_quiet_tick(prev_snap, snap)

    if snap.get("status") != "ok":
        analysis = {"skipped": "no_spot"}
    elif quiet and not force_agy and prev_record and prev_record.get("analysis"):
        analysis = {
            "skipped": "quiet_tick",
            "reused_from_ts": prev_record.get("snapshot", {}).get("ts_ist"),
            "previous_analysis": prev_record.get("analysis"),
        }
    else:
        analysis = analyze_with_agy(snap)

    record = {
        "ts_ist": snap["ts_ist"],
        "quiet_tick": quiet,
        "snapshot": snap,
        "analysis": analysis,
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LATEST_FILE.write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
    with _history_path(now_ist).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, default=str) + "\n")

    return record


def run_interval_loop() -> None:
    print(
        f"[chain_watcher] Starting interval={settings.interval_seconds}s "
        f"strike_range={settings.strike_range} instrument={settings.instrument_key}"
    )
    while True:
        now_ist = datetime.now(IST)
        if _is_market_open(now_ist):
            try:
                rec = run_once(force_agy=False)
                spot = rec.get("snapshot", {}).get("spot")
                bias = rec.get("analysis", {}).get("market_bias") or (
                    "QUIET_SKIP" if rec.get("analysis", {}).get("skipped") == "quiet_tick" else "ANALYZED"
                )
                print(f"[{rec['ts_ist']}] spot={spot} status={bias}")
            except Exception as exc:
                print(f"[{now_ist.isoformat()}] ERROR: {exc}")
        else:
            print(f"[{now_ist.isoformat()}] Outside market hours gate; sleeping...")

        time.sleep(settings.interval_seconds)
