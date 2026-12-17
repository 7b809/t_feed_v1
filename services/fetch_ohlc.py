"""Fetch the NIFTY 50 index OHLC quote from Upstox."""
from core.token_service import fetch_access_token
from core.logger import get_logger

logger = get_logger(__name__)
NIFTY_INSTRUMENT_KEY = "NSE_INDEX|Nifty 50"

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
        quote = data.get("NSE_INDEX:Nifty 50") or data.get(NIFTY_INSTRUMENT_KEY)
        if not quote:
            raise RuntimeError(f"NIFTY 50 quote missing from Upstox OHLC response: {list(data)}")
        last_price = quote.get("last_price")
        if last_price is None:
            raise RuntimeError("Upstox NIFTY 50 OHLC response does not contain last_price")
        result = {
            "instrument_key": NIFTY_INSTRUMENT_KEY,
            "last_price": float(last_price),
            "ohlc": quote.get("live_ohlc"),
            "previous_ohlc": quote.get("prev_ohlc"),
            "raw_quote": quote,
        }
        logger.info("Fetched NIFTY 50 OHLC; last_price=%s", result["last_price"])
        return result
    finally:
        client.close()
