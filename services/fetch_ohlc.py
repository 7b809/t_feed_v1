"""Fetch the NIFTY 50 index OHLC quote from Upstox."""
import math

from core.token_service import fetch_access_token
from core.logger import get_logger

logger = get_logger(__name__)
NIFTY_INSTRUMENT_KEY = "NSE_INDEX|Nifty 50"
NIFTY_RESPONSE_KEY = "NSE_INDEX:Nifty 50"


def fetch_nifty_ohlc() -> dict:
    import upstox_client

    token = fetch_access_token()
    configuration = upstox_client.Configuration()
    configuration.access_token = token
    client = upstox_client.ApiClient(configuration)
    try:
        api = upstox_client.MarketQuoteV3Api(client)
        response = api.get_market_quote_ohlc("I1", instrument_key=NIFTY_INSTRUMENT_KEY)
        payload = response.to_dict() if hasattr(response, "to_dict") else response
        data = payload.get("data", {}) if isinstance(payload, dict) else {}

        if not isinstance(data, dict):
            raise RuntimeError("NIFTY 50 quote missing from Upstox OHLC response")

        # Check key presence rather than truthiness: an empty quote is present,
        # but it is incomplete and should reach last_price validation.
        if NIFTY_RESPONSE_KEY in data:
            quote = data[NIFTY_RESPONSE_KEY]
        elif NIFTY_INSTRUMENT_KEY in data:
            quote = data[NIFTY_INSTRUMENT_KEY]
        else:
            raise RuntimeError(
                f"NIFTY 50 quote missing from Upstox OHLC response: {list(data)}"
            )

        if not isinstance(quote, dict) or "last_price" not in quote or quote["last_price"] is None:
            raise RuntimeError("Upstox NIFTY 50 OHLC response does not contain last_price")

        raw_last_price = quote["last_price"]
        if isinstance(raw_last_price, bool):
            raise RuntimeError("Upstox NIFTY 50 OHLC response contains invalid last_price")
        try:
            last_price = float(raw_last_price)
        except (TypeError, ValueError, OverflowError) as exc:
            raise RuntimeError(
                "Upstox NIFTY 50 OHLC response contains invalid last_price"
            ) from exc

        if not math.isfinite(last_price) or last_price <= 0:
            raise RuntimeError("Upstox NIFTY 50 OHLC response contains invalid last_price")

        result = {
            "instrument_key": NIFTY_INSTRUMENT_KEY,
            "last_price": last_price,
            "ohlc": quote.get("live_ohlc"),
            "previous_ohlc": quote.get("prev_ohlc"),
            "raw_quote": quote,
        }
        logger.info("Fetched NIFTY 50 OHLC; last_price=%s", result["last_price"])
        return result
    finally:
        client.close()
