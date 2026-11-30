# Standalone index spot and ATM CE/PE Supertrend API

## Routes

Internal: POST /api/v1/index/spot and POST /api/v1/index/supertrend (no API key).

External: POST /api/external/v1/index/spot and POST /api/external/v1/index/supertrend (X-API-Key header).

Set INDEX_SIGNAL_API_KEY to a private random secret of at least 32 characters. External callers send it in the X-API-Key header. It is not accepted in the request body. This authentication is independent of the existing JSON-body api_token used by other external routes.

Since internal routes intentionally have no API key, keep them behind a trusted network or restrict them at the reverse proxy/firewall.

## Supported strike intervals

| Index | Strike step |
|---|---:|
| NIFTY | 50 |
| BANKNIFTY | 100 |
| FINNIFTY | 50 |
| MIDCPNIFTY | 25 |
| SENSEX | 100 |
| BANKEX | 100 |

The mapping lives in services/index_registry.py and uses nearest-interval half-up rounding.

The supertrend request body is optional. You can submit the POST request with no body at all, or send an empty JSON object ({}). Both use NIFTY (NSE_INDEX|Nifty 50) and automatically discover the nearest available non-expired option expiry through the existing option-contract expiry-chain lookup. No fixed expiry date is hardcoded.

Example request body when you want to see or override the defaults:

```json
{
  "underlying_key": "NSE_INDEX|Nifty 50",
  "expiry": null
}
```

Omit `expiry` or set it to `null` to auto-resolve the nearest expiry. The resolved date is returned as `expiry_used`. You may provide an explicit `YYYY-MM-DD` expiry to override automatic discovery.

## Calculation

Fetch current index LTP, normalize spot, resolve nearest-expiry CE and PE contracts at that strike, fetch the preceding 11 calendar days of one-minute historical candles in inclusive batches of at most seven days, fetch current-session intraday candles, merge by timestamp (intraday wins duplicates), sort and discard the unfinished minute.

Supertrend uses ATR=10, multiplier=3.0, HL2 source, Wilder/RMA ATR, initial trend +1 and one-minute timeframe. Only each leg's last confirmed trend transition is returned. last_signal contains signal_type, price and time; these are null when no transition exists in the available confirmed data.

Each leg includes contract metadata: instrument_key, trading_symbol when available, instrument_type, exchange, segment, expiry, strike, lot size, tick size, freeze quantity, minimum lot and weekly flag. This API is read-only and never places orders.