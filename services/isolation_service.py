"""Orchestrate the 09:16 OHLC and 09:18 instrument-isolation stages."""
from datetime import datetime
from zoneinfo import ZoneInfo
from core.config import TIMEZONE
from core.logger import get_logger
from repositories.isolation_repository import get_daily, record_event, update_daily
from services.fetch_ohlc import fetch_nifty_ohlc
from services.instrument_service import fetch_nifty_option_instruments
from services.strike_service import calculate_target_strike, select_option_instruments
from services.storage_service import save_isolated_instruments
from services.telegram_service import TelegramService

logger = get_logger(__name__)

def _now() -> datetime:
    return datetime.now(ZoneInfo(TIMEZONE))

def _require_readiness(trading_date: str) -> dict:
    daily = get_daily(trading_date)
    readiness = (daily or {}).get("readiness")
    if not readiness or not readiness.get("ready"):
        raise RuntimeError("Today's 09:00 readiness checks did not pass; market-data workflow is blocked")
    return daily

def run_ohlc_stage() -> dict:
    now = _now()
    trading_date = now.date().isoformat()
    try:
        _require_readiness(trading_date)
        quote = fetch_nifty_ohlc()
        target = calculate_target_strike(quote["last_price"])
        update_daily(trading_date, {
            "index": "NIFTY",
            "ohlc": {
                "requested_at": now,
                "instrument_key": quote["instrument_key"],
                "last_price": quote["last_price"],
                "live_ohlc": quote.get("ohlc"),
                "previous_ohlc": quote.get("previous_ohlc"),
            },
            "strike_calculation": {
                "calculated_at": now,
                "last_price": quote["last_price"],
                "rounding_step": 50,
                "rule": "ceil(last_price / 50) * 50",
                "calculated_strike": target,
            },
            "workflow_status": "strike_calculated",
        }, now)
        record_event(trading_date, "nifty_ohlc_fetched_and_strike_calculated", now, {
            "instrument_key": quote["instrument_key"],
            "last_price": quote["last_price"],
            "calculated_strike": target,
        })
        logger.info("NIFTY target strike calculated: %s from %s", target, quote["last_price"])
        return {"trading_date": trading_date, "last_price": quote["last_price"], "calculated_strike": target}
    except Exception as exc:
        logger.exception("NIFTY OHLC stage failed")
        update_daily(trading_date, {"workflow_status": "ohlc_failed", "ohlc_error": str(exc)}, now)
        record_event(trading_date, "ohlc_stage_failed", now, {"error": str(exc)})
        raise

def run_isolation_stage() -> dict:
    now = _now()
    trading_date = now.date().isoformat()
    daily = _require_readiness(trading_date)
    strike_data = daily.get("strike_calculation")
    ohlc_data = daily.get("ohlc")
    if not strike_data or not ohlc_data:
        raise RuntimeError("Today's NIFTY strike calculation is missing; 09:16 OHLC stage may have failed")
    target = int(strike_data["calculated_strike"])
    try:
        api_payload = fetch_nifty_option_instruments()
        selection = select_option_instruments(api_payload["instruments"], target)
        display_time = now.strftime("%d %B %Y · %H:%M:%S IST")
        document = {
            "created_at": now.isoformat(),
            "trading_date": trading_date,
            "index": "NIFTY",
            "last_price": ohlc_data["last_price"],
            "ohlc_requested_at": ohlc_data["requested_at"].isoformat() if hasattr(ohlc_data["requested_at"], "isoformat") else ohlc_data["requested_at"],
            "calculated_at": strike_data["calculated_at"].isoformat() if hasattr(strike_data["calculated_at"], "isoformat") else strike_data["calculated_at"],
            "calculated_strike": target,
            "isolated_strike": selection["isolated_strike"],
            "expiry": selection["expiry"],
            "selection_type": selection["selection_type"],
            "instrument_api": {
                "requested_at": now.isoformat(),
                "status": api_payload.get("status"),
                "instrument_count": api_payload.get("instrument_count"),
                "processed_count": api_payload.get("processed_count"),
                "failed_count": api_payload.get("failed_count"),
            },
            "instruments": selection["instruments"],
            "created_at_display": display_time,
        }
        file_path = save_isolated_instruments(document)
        document["storage_file"] = file_path
        update_daily(trading_date, {
            "instrument_fetch": document["instrument_api"],
            "isolation": {
                "isolated_at": now,
                "target_strike": target,
                "isolated_strike": selection["isolated_strike"],
                "expiry": selection["expiry"],
                "selection_type": selection["selection_type"],
                "instruments": selection["instruments"],
                "storage_file": file_path,
            },
            "workflow_status": "isolated",
        }, now)
        record_event(trading_date, "nifty_options_isolated", now, {
            "calculated_strike": target,
            "isolated_strike": selection["isolated_strike"],
            "expiry": selection["expiry"],
            "selection_type": selection["selection_type"],
            "instruments": selection["instruments"],
            "storage_file": file_path,
            "api_instrument_count": api_payload.get("instrument_count"),
        })
        try:
            TelegramService().send_isolation(document)
            record_event(trading_date, "telegram_isolation_notification_sent", _now(), {
                "isolated_strike": selection["isolated_strike"],
                "storage_file": file_path,
            })
        except Exception as notification_error:
            logger.exception("Isolation saved, but Telegram notification failed")
            update_daily(trading_date, {
                "workflow_status": "isolated_notification_failed",
                "telegram_notification_error": str(notification_error),
            }, _now())
            record_event(trading_date, "telegram_isolation_notification_failed", _now(), {"error": str(notification_error)})
        logger.info("NIFTY instruments isolated and saved: strike=%s type=%s", selection["isolated_strike"], selection["selection_type"])
        return document
    except Exception as exc:
        logger.exception("NIFTY isolation stage failed")
        update_daily(trading_date, {"workflow_status": "isolation_failed", "isolation_error": str(exc)}, _now())
        record_event(trading_date, "isolation_stage_failed", _now(), {"error": str(exc)})
        raise
