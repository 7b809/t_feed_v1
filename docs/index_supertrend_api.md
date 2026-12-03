# Standalone index spot and ATM CE/PE Supertrend API

## Routes

Internal: POST /api/v1/index/spot and POST /api/v1/index/supertrend (no API key).

External: POST /api/external/v1/index/spot and POST /api/external/v1/index/supertrend (X-API-Key header).

External index callers send the shared EXTERNAL_API_SOURCE_TOKEN in the X-API-Key header. The token must be exactly 32 characters and is not accepted in the request body. Existing external order routes continue to use JSON-body api_token authentication when EXTERNAL_API_AUTH_ENABLED=true.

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

Fetch current index LTP, normalize spot, resolve nearest-expiry CE and PE contracts at that strike, and fetch one-minute historical plus current-session intraday candles for the underlying index and both option legs. Historical requests are split into inclusive batches of at most seven days; candles are merged by timestamp (intraday wins duplicates), sorted and unfinished one-minute candles are discarded.

Supertrend uses ATR=10, multiplier=3.0, HL2 source, Wilder/RMA ATR, initial trend +1 and one-minute timeframe for the underlying index, CE and PE. The response returns `underlying.last_signal`, `contracts.CE.last_signal` and `contracts.PE.last_signal`, each containing signal_type, price and time. If index candle retrieval or calculation fails, `underlying.supertrend_status` is `UNAVAILABLE`; the CE/PE results are still returned because the index signal is optional informational data.

Each leg includes contract metadata: instrument_key, trading_symbol when available, instrument_type, exchange, segment, expiry, strike, lot size, tick size, freeze quantity, minimum lot and weekly flag. This API is read-only and never places orders.

## Daily scheduled signal execution

The scheduled auto-execution task is separate from the read-only HTTP endpoints. When enabled, it runs at 15:39:10 Asia/Kolkata on configured weekdays. It independently evaluates the underlying index signal in the 15:20:10–15:29:10 IST window and the ATM CE/PE signals in the 15:30:10–15:39:10 IST window. Signal-window checks use the one-minute candle confirmation time (candle timestamp plus one minute), not the candle-open label. The latest previous signal is still reported when no fresh signal exists in a window; if no transition is available, the report shows no signal. The task inspects the complete confirmed-transition history to select the latest in-window event even when a later event exists outside that instrument's window.

Each of NIFTY, ATM CE and ATM PE contributes at most one directional vote, and only when its signal is FRESH inside that instrument's configured window. PREVIOUS, NO SIGNAL, UNVERIFIED and UNAVAILABLE signals are reported but do not vote. Vote mapping: NIFTY BULLISH → CE and BEARISH → PE; ATM CE BULLISH → CE and BEARISH → PE; ATM PE BULLISH → PE and BEARISH → CE. The task buys CE or PE when at least two of the three votes agree on that side (two-of-three or three-of-three). One fresh vote is insufficient; two fresh votes split one CE and one PE produce NO_TRADE; no fresh votes also produce NO_TRADE. The decision report records each instrument's vote or its non-counted freshness status, along with CE/PE vote totals. At most one MARKET BUY order is attempted using the existing budget-filtered option-order service, configured premium range and discovered expiry. The budget service selects the lowest-premium eligible contract on the selected side, which might not be the exact ATM contract used to calculate the signals.

The task calls Python services directly, not the external HTTP route, so no JSON api_token is required. The broker access token continues to come from MongoDB. Both INDEX_SIGNAL_AUTO_TRADE_ENABLED and TRADING_ENABLED must be true. The reused EXTERNAL_API_SOURCE_TOKEN must be exactly 32 characters, matching the external-order authentication contract. The task claims one MongoDB run record per IST date before accessing the broker and never automatically retries a claimed date. Telegram notification failures are non-fatal. An order acknowledgement indicates submission, not fill.
