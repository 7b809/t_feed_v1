"""Shared timestamp parsing and centralized exchange market-session rules."""
from __future__ import annotations
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

def parse_ts(value: Any) -> datetime | None:
    if isinstance(value, datetime): return value
    if not isinstance(value, str): return None
    try: return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError: return None

def parse_clock_time(value: str, *, setting_name: str = "market time") -> time:
    try: parsed = time.fromisoformat(str(value).strip())
    except (TypeError, ValueError) as exc: raise ValueError(f"{setting_name} must use HH:MM format") from exc
    if parsed.second or parsed.microsecond or parsed.tzinfo is not None: raise ValueError(f"{setting_name} must use HH:MM format")
    return parsed

def market_timezone(config) -> ZoneInfo:
    try: return ZoneInfo(config.market_timezone)
    except Exception as exc: raise ValueError(f"Invalid MARKET_TIMEZONE: {config.market_timezone}") from exc

def market_session(config) -> tuple[time, time]:
    return parse_clock_time(config.market_start_time, setting_name="MARKET_START_TIME"), parse_clock_time(config.market_end_time, setting_name="MARKET_END_TIME")

def localize_market_datetime(value: datetime, config) -> datetime:
    zone = market_timezone(config)
    return value.replace(tzinfo=zone) if value.tzinfo is None else value.astimezone(zone)

def is_market_open(now: datetime, config) -> bool:
    local = localize_market_datetime(now, config)
    start, end = market_session(config)
    clock = local.timetz().replace(tzinfo=None)
    return local.weekday() < 5 and start <= clock < end

def is_market_candle(timestamp: datetime, interval_minutes: int, config) -> bool:
    if interval_minutes < 1: return False
    local = localize_market_datetime(timestamp, config)
    start, end = market_session(config)
    clock = local.timetz().replace(tzinfo=None)
    candle_end = (local + timedelta(minutes=interval_minutes)).timetz().replace(tzinfo=None)
    return local.weekday() < 5 and clock >= start and candle_end <= end

def seconds_until_market_open(now: datetime, config) -> float:
    local = localize_market_datetime(now, config)
    start, _ = market_session(config)
    clock = local.timetz().replace(tzinfo=None)
    target_date = local.date() if clock < start else local.date() + timedelta(days=1)
    while target_date.weekday() >= 5:
        target_date += timedelta(days=1)
    target = datetime.combine(target_date, start, tzinfo=market_timezone(config))
    return max(1.0, (target - local).total_seconds())

def market_open_plus_minutes(config, minutes: int = 1) -> time:
    start, _ = market_session(config)
    return (datetime.combine(datetime.min.date(), start) + timedelta(minutes=max(0, minutes))).time()
