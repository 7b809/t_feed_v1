"""Continuous multi-index collection and analysis publisher."""
import asyncio
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from config import settings
from core.logger import get_logger
from runner import _is_market_open, run_once
from streaming import hub

IST = ZoneInfo("Asia/Kolkata")
logger = get_logger(__name__)


def _batch_message(index: str, record: dict) -> dict:
    snapshot = record.get("snapshot") or {}
    analysis = record.get("analysis") or {}
    if analysis.get("skipped") == "quiet_tick":
        analysis = analysis.get("previous_analysis") or analysis
    success = record.get("status") == "success"
    return {
        "type": "option_chain_update" if success else "error",
        "status": "success" if success else "failed",
        "index": index,
        "batch_id": str(uuid.uuid4()),
        "timestamp": snapshot.get("ts_ist") or datetime.now(IST).isoformat(timespec="seconds"),
        "data": {
            "instrument_key": record.get("instrument_key"),
            "spot": snapshot.get("spot"),
            "expiry": snapshot.get("expiry"),
            "market_snapshot": snapshot,
            "analysis": analysis,
        } if success else None,
        "error": None if success else {
            "code": "OPTION_CHAIN_PROCESSING_FAILED",
            "message": snapshot.get("error") or analysis.get("error") or "Option-chain processing failed",
        },
    }


async def run_background_engine() -> None:
    indexes = settings.index_instrument_keys or {}
    if not settings.option_chain_background_enabled:
        logger.warning("Background option-chain processing disabled by configuration")
        return
    if not indexes:
        logger.error("No index instrument keys configured")
        return

    logger.info("Background engine started: indices=%s interval=%ss",
                ",".join(indexes), settings.option_chain_interval_seconds)
    while True:
        started = asyncio.get_running_loop().time()
        if _is_market_open(datetime.now(IST)):
            for index, instrument_key in indexes.items():
                try:
                    record = await asyncio.to_thread(
                        run_once, force_agy=False, verbose=False,
                        index_name=index, instrument_key=instrument_key,
                    )
                    message = await hub.publish(index, _batch_message(index, record))
                    logger.info("[%s] Batch published: id=%s sequence=%s status=%s",
                                index, message["batch_id"], message["sequence"], message["status"])
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("[%s] Background processing failed", index)
                    await hub.publish(index, {
                        "type": "error", "status": "failed", "index": index,
                        "batch_id": str(uuid.uuid4()),
                        "timestamp": datetime.now(IST).isoformat(timespec="seconds"),
                        "data": None,
                        "error": {"code": "BACKGROUND_CYCLE_EXCEPTION",
                                  "message": f"{type(exc).__name__}: {exc}"},
                    })
        else:
            logger.debug("Outside market window; collection paused")
        elapsed = asyncio.get_running_loop().time() - started
        await asyncio.sleep(max(0.0, settings.option_chain_interval_seconds - elapsed))
