"""Fetch EMA option-instrument data with bounded polling."""
import time

import requests

from core.config import EMA_BASE_URL, INSTRUMENT_API_MAX_ATTEMPTS, INSTRUMENT_API_RETRY_SECONDS
from core.logger import get_logger

logger = get_logger(__name__)


def fetch_nifty_option_instruments() -> dict:
    if not EMA_BASE_URL:
        raise RuntimeError("EMA_BASE_URL is not configured")

    url = f"{EMA_BASE_URL}/api/v1/market-data/websocket-instruments"
    params = {"index": "NIFTY", "type": "options"}
    last_payload = None

    with requests.Session() as session:
        for attempt in range(1, INSTRUMENT_API_MAX_ATTEMPTS + 1):
            response = session.get(url, params=params, timeout=30)
            response.raise_for_status()
            payload = response.json()
            last_payload = payload
            status = str(payload.get("status", "")).lower()

            logger.info(
                "Option instrument request %s/%s: status=%s processed=%s total=%s failed=%s",
                attempt,
                INSTRUMENT_API_MAX_ATTEMPTS,
                status,
                payload.get("processed_count"),
                payload.get("instrument_count"),
                payload.get("failed_count"),
            )

            if status == "completed":
                instruments = payload.get("instruments")
                if not isinstance(instruments, list) or not instruments:
                    raise RuntimeError("Instrument API reports completed but returned no instruments")
                return payload

            if status != "in_progress":
                raise RuntimeError(
                    f"Unexpected instrument API response status: {status or 'missing'}; payload={payload}"
                )

            if attempt < INSTRUMENT_API_MAX_ATTEMPTS:
                time.sleep(INSTRUMENT_API_RETRY_SECONDS)

    raise TimeoutError(
        f"Option instruments remained in_progress after {INSTRUMENT_API_MAX_ATTEMPTS} attempts; "
        f"last response={last_payload}"
    )
