# Event intelligence and market snapshot foundation

This phase extends the existing event calendar. It reuses the current live collector and `MARKET_EVENT_REFRESH_EVERY_MINUTES` cadence (default 5); no second scheduler is introduced and deterministic option scoring is unchanged.

## Normalized model

Events remain in `MARKET_EVENTS_COLLECTION` (default `market_events`) in `MARKET_DATA_DATABASE` (default `REAL_TIME_TRADING_SIGNAL`).

- `event_type=scheduled`: source-provided calendar item; `scheduled_at` is required.
- `event_type=breaking_news`: article/announcement; `published_at` and `source_timestamp` are retained while `scheduled_at` remains null.
- Publication time is never substituted for scheduled/occurrence time. Provider first-seen timestamps (for example GDELT seendate) remain source_timestamp and are not relabelled as publication time.
- Provenance includes source name, article URL, feed URL, source timestamp and verification state.
- Actual, forecast, previous and revised_previous remain null unless supplied by a provider.
- Instrument/index relevance is retained in affected_instruments and affected_indices.

## Sources

RBI and SEBI RSS are enabled by default:
- RBI press releases: https://www.rbi.org.in/pressreleases_rss.xml\n- RBI notifications: https://www.rbi.org.in/notifications_rss.xml
- SEBI RSS: https://www.sebi.gov.in/sebirss.xml

RSS entries are breaking-news records, not calendar entries. Add other official RSS feeds (including NSE) using `MARKET_EVENT_RSS_FEEDS_JSON`; copy NSE URLs directly from the official NSE RSS directory rather than guessing them.

```json
[{"name":"NSE_ANNOUNCEMENTS","url":"https://<official-feed-url>","country":"IN","category":"CORPORATE_DISCLOSURE"}]
```

Scheduled calendars continue to use `MARKET_EVENT_FEEDS_JSON`, a JSON array of HTTPS feeds returning either a list or `{"events":[...]}`. Each scheduled item needs title, timezone-aware scheduled_at, timezone-aware source_timestamp and source_url. Optional actual/forecast/previous/revised_previous/importance/instrument fields are stored when present.

MoSPI publishes its Advance Release Calendar as a document on its official Release Calendar page. This commit does not scrape changing PDF URLs or invent a release time for date-only entries. A dedicated PDF/calendar adapter is still required before claiming automated MoSPI coverage.

### Optional Upstox News

Set `MARKET_EVENT_INSTRUMENT_KEYS` to comma-separated tracked instrument keys. The existing UPSTOX_ACCESS_TOKEN is reused. The adapter calls read-only GET `https://api.upstox.com/v2/news`, batches at most 30 keys per request and records headline, summary, article URL, publication time and affected instrument. No token is persisted.

### Optional GDELT

Set `MARKET_EVENT_GDELT_QUERIES_JSON` to a JSON array of search strings. The adapter uses GDELT DOC 2.0 article-list API over a 24-hour window. Treat GDELT as discovery context, not an official verification source.

```json
["(RBI OR Reserve Bank of India) (liquidity OR repo OR policy)","India market geopolitical risk"]
```

## Failure handling and MCP

Each provider is fetched independently. Provider errors appear in event_ingestion.errors; one provider failure does not stop other providers. HTTP requests are GET-only and time-bounded. Configured feed URLs must use HTTPS. Duplicate-key errors are counted; other database errors are surfaced.

The read-only MCP service adds `get_breaking_market_news(instrument_key, hours, limit)` alongside existing event radar and event-market context tools. Retrieve scheduled events and breaking news separately.

Classify report statements as SOURCED_FACT, CALCULATED_METRIC or AI_INTERPRETATION. Temporal association is not causation. Event intelligence remains separate from CALL_BIAS, PUT_BIAS and NO_CLEAR_EDGE.

## Not enabled yet

Trading Economics requires a provisioned API plan/key and confirmation of data/redistribution rights; credentials are not assumed. SwiftCog and MarketNewsAPI are not enabled. NSE and MoSPI need source-specific feed/calendar configuration before being described as active.
