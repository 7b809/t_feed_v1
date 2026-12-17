import upstox_client
from upstox_client.rest import ApiException
from core.token_service import fetch_access_token

configuration = upstox_client.Configuration()
access_token = fetch_access_token()
configuration.access_token = access_token

api_instance = upstox_client.MarketQuoteV3Api(upstox_client.ApiClient(configuration))

instruments = [
    {"instrument_key": "NSE_INDEX|Nifty 50", "trading_symbol": "NIFTY"},
    {"instrument_key": "NSE_FO|58620", "trading_symbol": "NIFTY 25600 CE 22 DEC 26"},
]

instrument_keys = ",".join(item["instrument_key"] for item in instruments)
interval = "I1"  # 1-minute interval

try:
    response = api_instance.get_market_quote_ohlc(interval, instrument_key=instrument_keys)
    print(response)

    # Optional: inspect parsed dict / individual instrument data
    if hasattr(response, "to_dict"):
        data = response.to_dict().get("data", {})
        for item in instruments:
            key = item["instrument_key"]
            symbol = item["trading_symbol"]
            print(f"\n--- {symbol} ({key}) ---")
            print(data.get(key))
except ApiException as e:
    print(f"Exception when calling MarketQuoteV3Api->get_market_quote_ohlc: {e}\n")


# {'data': {'NSE_FO:NIFTY26D2225600CE': {'instrument_token': 'NSE_FO|58620',
#                                        'last_price': 203.95,
#                                        'live_ohlc': {'close': 203.95,
#                                                      'high': 204.0,
#                                                      'low': 200.65,
#                                                      'open': 202.75,
#                                                      'ts': 1797502440000,
#                                                      'volume': 177320},
#                                        'prev_ohlc': {'close': 202.25,
#                                                      'high': 202.7,
#                                                      'low': 197.75,
#                                                      'open': 198.2,
#                                                      'ts': 1797502380000,
#                                                      'volume': 155415}},
#           'NSE_INDEX:Nifty 50': {'instrument_token': 'NSE_INDEX|Nifty 50',
#                                  'last_price': 25660.25,
#                                  'live_ohlc': {'close': 25660.25,
#                                                'high': 25660.25,
#                                                'low': 25660.25,
#                                                'open': 25660.25,
#                                                'ts': 1797502200000,
#                                                'volume': 0},
#                                  'prev_ohlc': {'close': 25660.25,
#                                                'high': 25662.55,
#                                                'low': 25660.25,
#                                                'open': 25662.55,
#                                                'ts': 1797502140000,
#                                                'volume': 0}}},
#  'status': 'success'}