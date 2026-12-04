
import gzip
import json
import os
import re
import shutil
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import upstox_client
from isolation_repository import load_isolation_snapshot

# ================= Configuration =================
IST = ZoneInfo("Asia/Kolkata")
MARKET_START = (9, 0)
MARKET_END = (16, 0)
NIFTY_INDEX_KEY = "NSE_INDEX|Nifty 50"
GIFT_NIFTY_INDEX_KEY = "GLOBAL_INDEX|SGX NIFTY"
GIFT_NIFTY_REFRESH_SECONDS = max(120, int(os.getenv("GIFT_NIFTY_REFRESH_SECONDS", "120")))
GIFT_SESSION_1_START = (5, 15)
GIFT_SESSION_1_END = (15, 40)
GIFT_SESSION_2_START = (16, 5)
GIFT_SESSION_2_END = (2, 45)
GLOBAL_INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/global.json.gz"
GLOBAL_INDEX_NAMES = {
    item.strip().upper()
    for item in os.getenv(
        "GLOBAL_INDEX_NAMES",
        "HANG SENG,DOW JONES,FTSE 100,S&P,DAX,US TECH 100,NIKKEI 225",
    ).split(",")
    if item.strip()
}
GLOBAL_INDEX_INSTRUMENTS = {}
GLOBAL_INDEX_METADATA = {}
_global_live_lock = threading.Lock()
_global_live_states = {}
LOCAL_RUNTIME_DIR = ".runtime"
LOCAL_INSTRUMENT_SNAPSHOT = os.path.join(LOCAL_RUNTIME_DIR, "isolation_instruments.json")
PREOPEN_CLEANUP_MARKER_DIR = os.path.join(LOCAL_RUNTIME_DIR, "preopen_cleanup")
INSTRUMENTS = {
    NIFTY_INDEX_KEY: "NIFTY 50",
    GIFT_NIFTY_INDEX_KEY: "GIFT NIFTY",
}
_instruments_lock = threading.RLock()
_loaded_event_signature = None
_loaded_event_date = None
ISOLATION_POLL_SECONDS = max(5, int(os.getenv("ISOLATION_POLL_SECONDS", "30")))

ATR_PERIOD = 10
MULTIPLIER = 3.0
USE_SMA_ATR = True

TIMEFRAMES = [
    ("minutes", "1"),
]

DATA_ROOT_DIR = "data"
SHOW_ONLY_TODAY_SIGNALS = True

# In-memory state shared with Flask
_live_state = {
    "last_run": None,
    "cycle_rows": [],
    "latest_signals": [],
    "last_but_one": [],
    "new_live": [],
    "log_file": None,
    "from_cache": False,
    "is_fetching": False,
    "status_message": "Idle",
}
_state_lock = threading.Lock()
_run_lock = threading.Lock()

# In-memory GIFT NIFTY candles are limited to the active continuous session.
_gift_session_lock = threading.Lock()
_gift_session_candles = pd.DataFrame()
_gift_session_start = None


def _get_instruments():
    with _instruments_lock:
        return dict(INSTRUMENTS)


def _normalize_global_name(value):
    return re.sub(r"[^A-Z0-9]+", "", str(value or "").upper())


def _load_selected_global_indexes():
    """Load selected GLOBAL_INDEX records from Upstox's official global master.

    GLOBAL_INDICATOR records are intentionally excluded. Instrument keys are
    resolved from the master file rather than guessed or hardcoded.
    """
    global GLOBAL_INDEX_INSTRUMENTS, GLOBAL_INDEX_METADATA

    request = urllib.request.Request(
        GLOBAL_INSTRUMENTS_URL,
        headers={"User-Agent": "Real-Time-Trading-Signal/1.0"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        raw = response.read()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    decoded = json.loads(raw.decode("utf-8"))

    if isinstance(decoded, list):
        records = decoded
    elif isinstance(decoded, dict):
        records = (
            decoded.get("data")
            or decoded.get("instruments")
            or decoded.get("records")
            or []
        )
    else:
        records = []

    if isinstance(records, dict):
        records = list(records.values())

    selected = {}
    metadata = {}
    aliases = {
        "HANG SENG": {"HANGSENG", "HANGSENGINDEX"},
        "DOW JONES": {"DOWJONES", "DOWJONESINDUSTRIALAVERAGE"},
        "FTSE 100": {"FTSE100", "FTSE"},
        "S&P": {"SP", "SP500", "SANDP500"},
        "DAX": {"DAX", "DAX40"},
        "US TECH 100": {"USTECH100", "NASDAQ100", "NASDAQ"},
        "NIKKEI 225": {"NIKKEI225", "NIKKEI"},
    }

    for record in records:
        if not isinstance(record, dict):
            continue
        if str(record.get("segment", "")).upper() != "GLOBAL_INDEX":
            continue
        key = record.get("instrument_key")
        if not isinstance(key, str) or not key.startswith("GLOBAL_INDEX|"):
            continue

        name = record.get("name") or record.get("trading_symbol") or key.split("|", 1)[1]
        candidates = {
            _normalize_global_name(record.get("name")),
            _normalize_global_name(record.get("trading_symbol")),
        }
        matched_name = next(
            (
                configured_name
                for configured_name in GLOBAL_INDEX_NAMES
                if candidates.intersection(aliases.get(configured_name, {_normalize_global_name(configured_name)}))
            ),
            None,
        )
        if not matched_name:
            continue

        selected[key] = str(name).strip().upper()
        metadata[key] = record

    GLOBAL_INDEX_INSTRUMENTS = selected
    GLOBAL_INDEX_METADATA = metadata
    print(
        f"  [GLOBAL] Loaded {len(selected)} selected GLOBAL_INDEX instrument(s) "
        f"from Upstox master; GLOBAL_INDICATOR excluded"
    )
    if not selected:
        print(
            "  [GLOBAL][WARN] No configured global indices matched the Upstox master. "
            "Check GLOBAL_INDEX_NAMES and the global instruments file."
        )
    return selected


def _parse_global_weekly_time(value):
    """Parse Upstox schedule text such as '6.30AM Monday' into week minutes."""
    match = re.match(
        r"^\s*(\d{1,2})[.:](\d{2})\s*(AM|PM)\s+([A-Za-z]+)\s*$",
        str(value or ""),
        re.IGNORECASE,
    )
    if not match:
        return None
    hour = int(match.group(1)) % 12
    minute = int(match.group(2))
    if match.group(3).upper() == "PM":
        hour += 12
    day_name = match.group(4).lower()
    weekdays = {
        "monday": 0, "tuesday": 1, "wednesday": 2,
        "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6,
    }
    if day_name not in weekdays or minute > 59:
        return None
    return weekdays[day_name] * 1440 + hour * 60 + minute


def _get_global_session_start(now, metadata):
    """Return the active weekly session start for a global index, or None."""
    start_minute = _parse_global_weekly_time(metadata.get("start_time"))
    end_minute = _parse_global_weekly_time(metadata.get("end_time"))
    if start_minute is None or end_minute is None:
        return None

    week_minutes = 7 * 24 * 60
    current_minute = now.weekday() * 1440 + now.hour * 60 + now.minute
    elapsed = (current_minute - start_minute) % week_minutes
    duration = (end_minute - start_minute) % week_minutes
    if elapsed > duration:
        return None
    return now.replace(second=0, microsecond=0) - timedelta(minutes=elapsed)


def _global_refresh_seconds(metadata):
    match = re.search(r"(\d+)", str(metadata.get("latency", "")))
    return max(20, int(match.group(1))) if match else 120


def _is_market_hours(now):
    current = (now.hour, now.minute)
    return MARKET_START <= current < MARKET_END


def _get_gift_nifty_session_start(now):
    """Return the active continuous GIFT NIFTY session start, or None.

    Regular trading is Monday-Friday, 05:15-15:40 and 16:05-02:45 IST.
    The second session may continue into the following calendar day.
    """
    current = (now.hour, now.minute)
    if now.weekday() < 5:
        if GIFT_SESSION_1_START <= current < GIFT_SESSION_1_END:
            return now.replace(hour=5, minute=15, second=0, microsecond=0)
        if current >= GIFT_SESSION_2_START:
            return now.replace(hour=16, minute=5, second=0, microsecond=0)

    if current < GIFT_SESSION_2_END:
        previous_day = now.date() - timedelta(days=1)
        if previous_day.weekday() < 5:
            return datetime(
                previous_day.year, previous_day.month, previous_day.day,
                16, 5, tzinfo=IST,
            )
    return None


def _read_local_instrument_snapshot(trade_date):
    try:
        with open(LOCAL_INSTRUMENT_SNAPSHOT, "r", encoding="utf-8") as handle:
            snapshot = json.load(handle)
        if snapshot.get("trade_date_ist") != trade_date.strftime("%Y-%m-%d"):
            return None
        if not isinstance(snapshot.get("instruments"), dict):
            return None
        return snapshot
    except FileNotFoundError:
        return None
    except Exception as exc:
        print(f"  [CACHE][WARN] Could not load local instrument snapshot: {exc}")
        return None


def _save_local_instrument_snapshot(snapshot):
    os.makedirs(LOCAL_RUNTIME_DIR, exist_ok=True)
    temp_path = LOCAL_INSTRUMENT_SNAPSHOT + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(snapshot, handle, indent=2, ensure_ascii=False)
    os.replace(temp_path, LOCAL_INSTRUMENT_SNAPSHOT)


def _apply_instrument_snapshot(snapshot, persist=False):
    global _loaded_event_signature, _loaded_event_date
    discovered = dict(snapshot.get("instruments") or {})
    discovered.setdefault(NIFTY_INDEX_KEY, "NIFTY 50")
    discovered.setdefault(GIFT_NIFTY_INDEX_KEY, "GIFT NIFTY")
    discovered.update(GLOBAL_INDEX_INSTRUMENTS)
    with _instruments_lock:
        previous = dict(INSTRUMENTS)
        INSTRUMENTS.clear()
        INSTRUMENTS.update(discovered)
    changed_keys = {
        key for key in set(previous) | set(discovered)
        if previous.get(key) != discovered.get(key)
    }
    _loaded_event_signature = snapshot.get("signature")
    _loaded_event_date = snapshot.get("trade_date_ist")
    if persist:
        _save_local_instrument_snapshot(snapshot)
    if changed_keys:
        print(
            f"  [INSTRUMENTS] Refreshed local universe: {len(discovered)} instrument(s); "
            f"{len(changed_keys)} key/name change(s)"
        )
    return changed_keys


def _reset_instruments_for_date(trade_date):
    global _loaded_event_signature, _loaded_event_date
    with _instruments_lock:
        INSTRUMENTS.clear()
        INSTRUMENTS[NIFTY_INDEX_KEY] = "NIFTY 50"
        INSTRUMENTS[GIFT_NIFTY_INDEX_KEY] = "GIFT NIFTY"
        INSTRUMENTS.update(GLOBAL_INDEX_INSTRUMENTS)
    _loaded_event_signature = None
    _loaded_event_date = None


def _run_preopen_cleanup_once(trade_date):
    """Delete the previous data tree once per calendar date, strictly before 09:00 IST."""
    now = datetime.now(IST)
    if now.date() != trade_date or (now.hour, now.minute) >= MARKET_START:
        return False

    os.makedirs(PREOPEN_CLEANUP_MARKER_DIR, exist_ok=True)
    marker = os.path.join(PREOPEN_CLEANUP_MARKER_DIR, trade_date.strftime("%Y-%m-%d") + ".done")
    if os.path.exists(marker):
        return False

    if os.path.isdir(DATA_ROOT_DIR):
        shutil.rmtree(DATA_ROOT_DIR)
        print(f"  [CLEANUP] Removed previous data tree: {DATA_ROOT_DIR}/")
    os.makedirs(DATA_ROOT_DIR, exist_ok=True)

    # A prior date's cached event set must never seed today's instruments.
    try:
        os.remove(LOCAL_INSTRUMENT_SNAPSHOT)
    except FileNotFoundError:
        pass

    with open(marker, "w", encoding="utf-8") as handle:
        handle.write(now.isoformat())
    _reset_instruments_for_date(trade_date)
    print(f"  [CLEANUP] Pre-market cleanup completed for {trade_date}")
    return True


def get_state():
    with _state_lock:
        state = dict(_live_state)
    state["instruments"] = [
        {"instrument_key": key, "trading_symbol": name}
        for key, name in _get_instruments().items()
    ]
    for item in state["instruments"]:
        key = item["instrument_key"]
        if key.startswith("GLOBAL_INDEX|"):
            item["segment"] = "GLOBAL_INDEX"
            item["latency"] = GLOBAL_INDEX_METADATA.get(key, {}).get("latency") or (
                "120 Seconds" if key == GIFT_NIFTY_INDEX_KEY else None
            )
            item["data_mode"] = "INTRADAY_CANDLES"
        elif key.startswith("GLOBAL_INDICATOR|"):
            item["segment"] = "GLOBAL_INDICATOR"
        else:
            item["segment"] = key.split("|", 1)[0]
    state["global_instruments"] = [
        {
            "instrument_key": key,
            "name": name,
            "latency": GLOBAL_INDEX_METADATA.get(key, {}).get("latency") or (
                "120 Seconds" if key == GIFT_NIFTY_INDEX_KEY else None
            ),
            "start_time": GLOBAL_INDEX_METADATA.get(key, {}).get("start_time") or (
                "05:15 IST Mon-Fri" if key == GIFT_NIFTY_INDEX_KEY else None
            ),
            "end_time": GLOBAL_INDEX_METADATA.get(key, {}).get("end_time") or (
                "02:45 IST Saturday" if key == GIFT_NIFTY_INDEX_KEY else None
            ),
        }
        for key, name in _get_instruments().items()
        if key.startswith("GLOBAL_INDEX|")
    ]
    state["instrument_count"] = len(state["instruments"])
    return state


def _set_state(**kwargs):
    with _state_lock:
        _live_state.update(kwargs)


# ================= Folder Name Helpers =================
def sanitize_folder_name(name: str, fallback_key: str = "") -> str:
    raw = (name or "").strip().lower()
    slug = re.sub(r"[^a-z0-9]+", "_", raw).strip("_")
    if slug:
        return slug
    key_slug = re.sub(r"[^a-z0-9]+", "_", (fallback_key or "instrument").lower()).strip("_")
    return key_slug or "instrument"


def get_date_folder(d) -> str:
    """Return the date-first storage directory: data/YYYY-MM-DD/."""
    return os.path.join(DATA_ROOT_DIR, d.strftime("%Y-%m-%d"))


def get_instrument_folder(inst_key: str, d, inst_name: str = "") -> str:
    resolved_name = inst_name or _get_instruments().get(inst_key, inst_key)
    return os.path.join(
        get_date_folder(d),
        sanitize_folder_name(resolved_name, inst_key),
    )


def get_instrument_signal_file(inst_key: str, d, inst_name: str = "") -> str:
    folder = get_instrument_folder(inst_key, d, inst_name)
    return os.path.join(folder, "signals.json")


def get_summary_log_path(d) -> str:
    return os.path.join(get_date_folder(d), "snapshot.json")


# ================= Timezone Helper =================
def to_naive_local(series: pd.Series) -> pd.Series:
    s = pd.to_datetime(series)
    if getattr(s.dt, "tz", None) is not None:
        s = s.dt.tz_localize(None)
    return s


# ================= Supertrend Calculation =================
def calc_supertrend(df: pd.DataFrame, period=10, multiplier=3.0, use_atr=True):
    if len(df) < period + 2:
        return None

    high = df["high"].values
    low = df["low"].values
    close = df["close"].values
    src = (high + low) / 2.0

    tr = [high[0] - low[0]]
    for i in range(1, len(df)):
        tr.append(max(
            high[i] - low[i],
            abs(high[i] - close[i - 1]),
            abs(low[i] - close[i - 1]),
        ))

    if use_atr:
        atr = [tr[0]]
        for i in range(1, len(tr)):
            atr.append((atr[i - 1] * (period - 1) + tr[i]) / period)
    else:
        atr = []
        for i in range(len(tr)):
            if i < period - 1:
                atr.append(tr[i])
            else:
                atr.append(sum(tr[i - period + 1:i + 1]) / period)

    up = [src[i] - multiplier * atr[i] for i in range(len(src))]
    dn = [src[i] + multiplier * atr[i] for i in range(len(src))]

    final_up = [up[0]]
    final_dn = [dn[0]]
    trend = [1]

    for i in range(1, len(df)):
        prev_up = final_up[i - 1]
        prev_dn = final_dn[i - 1]
        prev_close = close[i - 1]
        prev_trend = trend[i - 1]

        cur_up = max(up[i], prev_up) if prev_close > prev_up else up[i]
        cur_dn = min(dn[i], prev_dn) if prev_close < prev_dn else dn[i]

        if prev_trend == -1 and close[i] > prev_dn:
            cur_trend = 1
        elif prev_trend == 1 and close[i] < prev_up:
            cur_trend = -1
        else:
            cur_trend = prev_trend

        final_up.append(cur_up)
        final_dn.append(cur_dn)
        trend.append(cur_trend)

    return pd.DataFrame({"up": final_up, "dn": final_dn, "trend": trend})


def check_signal(df: pd.DataFrame):
    if df is None or len(df) < 3:
        return None
    st = calc_supertrend(df, ATR_PERIOD, MULTIPLIER, USE_SMA_ATR)
    if st is None or len(st) < 2:
        return None
    prev_trend = st["trend"].iloc[-2]
    cur_trend = st["trend"].iloc[-1]
    if prev_trend == -1 and cur_trend == 1:
        return "BUY"
    if prev_trend == 1 and cur_trend == -1:
        return "SELL"
    return None


def get_supertrend_snapshot(df: pd.DataFrame):
    """Return the current Supertrend direction and active trailing band."""
    if df is None or len(df) < ATR_PERIOD + 2:
        return {"supertrend_signal": "WARMUP", "supertrend_value": None}

    st = calc_supertrend(df, ATR_PERIOD, MULTIPLIER, USE_SMA_ATR)
    if st is None or st.empty:
        return {"supertrend_signal": "WARMUP", "supertrend_value": None}

    trend = int(st["trend"].iloc[-1])
    signal = "BUY" if trend == 1 else "SELL"
    active_band = st["up"].iloc[-1] if trend == 1 else st["dn"].iloc[-1]
    return {
        "supertrend_signal": signal,
        "supertrend_value": round(float(active_band), 2),
    }


def detect_all_flips(df: pd.DataFrame, period=ATR_PERIOD, multiplier=MULTIPLIER, use_atr=USE_SMA_ATR):
    if df is None or len(df) < period + 2:
        return []
    st = calc_supertrend(df, period, multiplier, use_atr)
    if st is None or len(st) < 2:
        return []

    flips = []
    trend_vals = st["trend"].values
    closes = df["close"].values
    ts_vals = df["timestamp"].values

    for i in range(1, len(trend_vals)):
        if trend_vals[i - 1] == trend_vals[i]:
            continue
        side = "BUY" if (trend_vals[i - 1] == -1 and trend_vals[i] == 1) else "SELL"
        flips.append({
            "timestamp": pd.Timestamp(ts_vals[i]).to_pydatetime(),
            "side": side,
            "price": float(closes[i]),
        })
    return flips


def derive_flip_signals(inst_key, inst_name, tf_label, merged_df):
    out = []
    for f in detect_all_flips(merged_df):
        out.append({
            "instrument_key": inst_key,
            "name": inst_name,
            "timeframe": tf_label,
            "side": f["side"],
            "price": f["price"],
            "detected_at": f["timestamp"].strftime("%Y-%m-%d %H:%M:%S"),
            "source": "CANDLE_DERIVED",
        })
    return out


# ================= Data Fetching =================
def fetch_historical_10d(instrument_key, interval_unit, multiplier, ref_date):
    api = upstox_client.HistoryV3Api()
    start = ref_date - timedelta(days=12)
    all_dfs = []
    current = start
    while current < ref_date:
        batch_end = min(current + timedelta(days=3), ref_date)
        try:
            resp = api.get_historical_candle_data1(
                instrument_key, interval_unit, multiplier,
                batch_end.strftime("%Y-%m-%d"), current.strftime("%Y-%m-%d"),
            )
            candles = resp.data.candles if hasattr(resp, "data") and resp.data else []
            if candles:
                df = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])
                all_dfs.append(df)
        except Exception as e:
            print(f"  [WARN] Hist {instrument_key} {current}: {e}")
        current = batch_end

    if not all_dfs:
        return None
    df = pd.concat(all_dfs, ignore_index=True)
    df["timestamp"] = to_naive_local(df["timestamp"])
    df = df.sort_values("timestamp").drop_duplicates(subset=["timestamp"], keep="last")
    for c in ["open", "high", "low", "close"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.dropna(subset=["close"]).reset_index(drop=True)


def fetch_intraday(instrument_key, interval_unit, multiplier):
    api = upstox_client.HistoryV3Api()
    try:
        resp = api.get_intra_day_candle_data(instrument_key, interval_unit, multiplier)
        candles = resp.data.candles if hasattr(resp, "data") and resp.data else []
        if not candles:
            return None
        df = pd.DataFrame(candles, columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])
        df["timestamp"] = to_naive_local(df["timestamp"])
        for c in ["open", "high", "low", "close"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        return df.dropna(subset=["close"]).sort_values("timestamp").reset_index(drop=True)
    except Exception as e:
        print(f"  [ERR]  Intraday {instrument_key}: {e}")
        return None


# ================= Persistence & Daily Cleanup =================
def cleanup_previous_days(today_date):
    """Remove date-first data folders older than today and prune legacy dated files."""
    today_str = today_date.strftime("%Y-%m-%d")

    if not os.path.isdir(DATA_ROOT_DIR):
        return

    for entry in os.listdir(DATA_ROOT_DIR):
        entry_path = os.path.join(DATA_ROOT_DIR, entry)
        if not os.path.isdir(entry_path):
            # Remove legacy root-level daily snapshot files.
            match = re.search(r"(\d{4}-\d{2}-\d{2})\.json$", entry)
            if match and match.group(1) < today_str:
                try:
                    os.remove(entry_path)
                except Exception as exc:
                    print(f"  [WARN] Cleanup failed for {entry_path}: {exc}")
            continue

        # New layout: data/YYYY-MM-DD/<instrument>/signals.json.
        if (
            len(entry) == 10
            and entry[4] == "-"
            and entry[7] == "-"
            and entry < today_str
        ):
            try:
                shutil.rmtree(entry_path)
                print(f"  [CLEANUP] Removed previous date folder: {entry_path}")
            except Exception as exc:
                print(f"  [WARN] Cleanup failed for {entry_path}: {exc}")
            continue

        # Legacy layout: data/<instrument>/signals_YYYY-MM-DD.json.
        # Keep today's legacy file untouched; it is not used by the date-first loader.
        for filename in os.listdir(entry_path):
            file_path = os.path.join(entry_path, filename)
            if not os.path.isfile(file_path):
                continue
            match = re.search(r"(\d{4}-\d{2}-\d{2})\.json$", filename)
            if match and match.group(1) < today_str:
                try:
                    os.remove(file_path)
                    print(f"  [CLEANUP] Removed legacy previous-day file: {file_path}")
                except Exception as exc:
                    print(f"  [WARN] Cleanup failed for {file_path}: {exc}")


def load_instrument_store(inst_key: str, d, inst_name: str = ""):
    p = get_instrument_signal_file(inst_key, d, inst_name)
    if not os.path.exists(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        if isinstance(data, list):
            return {
                "date": d.strftime("%Y-%m-%d"),
                "instrument_key": inst_key,
                "name": inst_name or _get_instruments().get(inst_key, inst_key),
                "saved_at": None,
                "signals": data,
                "cycle_row": None,
                "new_live": [],
            }
    except Exception as e:
        print(f"  [WARN] Failed to read {p}: {e}")
    return None


def save_instrument_store(inst_key: str, d, payload: dict, inst_name: str = ""):
    folder = get_instrument_folder(inst_key, d, inst_name)
    os.makedirs(folder, exist_ok=True)
    p = get_instrument_signal_file(inst_key, d, inst_name)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    return p


def append_signal(signals, instrument_key, name, timeframe_str, side, price, now, source="LIVE"):
    record = {
        "instrument_key": instrument_key,
        "name": name,
        "timeframe": timeframe_str,
        "side": side,
        "price": price,
        "detected_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
    }
    for s in signals[-50:]:
        if (
            s.get("instrument_key") == instrument_key
            and s.get("timeframe") == timeframe_str
            and s.get("side") == side
            and abs(float(s.get("price", 0.0)) - price) < 0.01
        ):
            return False
    signals.append(record)
    return True


def merge_derived_into_signals(signals, derived):
    existing = set(
        (
            s.get("instrument_key"),
            s.get("timeframe"),
            s.get("side"),
            round(float(s.get("price", 0.0)), 2),
            s.get("detected_at"),
        )
        for s in signals
    )
    added = 0
    for d in derived:
        key = (
            d["instrument_key"],
            d["timeframe"],
            d["side"],
            round(float(d["price"]), 2),
            d["detected_at"],
        )
        if key in existing:
            continue
        signals.append(d)
        existing.add(key)
        added += 1
    signals.sort(key=lambda x: x.get("detected_at", ""))
    return added


# ================= View Helpers =================
def latest_signal_per_instrument(signals, inst_keys, today_str, only_today=True):
    latest = {}
    for s in signals:
        if s.get("instrument_key") not in inst_keys:
            continue
        if only_today and not str(s.get("detected_at", "")).startswith(today_str):
            continue
        k = (s.get("instrument_key"), s.get("timeframe"))
        cur = latest.get(k)
        if cur is None or s.get("detected_at", "") > cur.get("detected_at", ""):
            latest[k] = s
    return list(latest.values())


def get_last_but_one(signals, inst_key, tf, today_str=None):
    matching = [
        s
        for s in signals
        if s.get("instrument_key") == inst_key
        and s.get("timeframe") == tf
        and (today_str is None or str(s.get("detected_at", "")).startswith(today_str))
    ]
    if len(matching) < 2:
        return None
    return matching[-2]


def build_last_but_one_rows(signals, today_str=None):
    rows = []
    for inst_key, inst_name in _get_instruments().items():
        for unit, mult in TIMEFRAMES:
            tf_label = f"{mult}min"
            rec = get_last_but_one(signals, inst_key, tf_label, today_str)
            if rec:
                rows.append({
                    "name": inst_name,
                    "key": inst_key,
                    "tf": tf_label,
                    "side": rec.get("side"),
                    "price": float(rec.get("price", 0)),
                    "detected_at": rec.get("detected_at"),
                })
    return rows


def _collect_from_instrument_stores(d):
    today_str = d.strftime("%Y-%m-%d")
    all_signals = []
    cycle_rows = []
    new_found = []
    saved_times = []
    loaded_count = 0
    loaded_keys = []

    for inst_key, inst_name in _get_instruments().items():
        store = load_instrument_store(inst_key, d, inst_name)
        if not store:
            continue
        loaded_count += 1
        loaded_keys.append(inst_key)
        if store.get("saved_at"):
            saved_times.append(store["saved_at"])
        all_signals.extend(store.get("signals", []))
        if store.get("cycle_row"):
            cycle_rows.append(store["cycle_row"])
        new_found.extend(store.get("new_live", []))

    all_signals.sort(key=lambda x: x.get("detected_at", ""))
    inst_key_set = set(_get_instruments().keys())
    latest_rows = latest_signal_per_instrument(
        all_signals, inst_key_set, today_str, only_today=SHOW_ONLY_TODAY_SIGNALS
    )
    lb1_rows = build_last_but_one_rows(
        all_signals, today_str if SHOW_ONLY_TODAY_SIGNALS else None
    )
    latest_saved = max(saved_times) if saved_times else None

    return {
        "loaded_count": loaded_count,
        "loaded_keys": loaded_keys,
        "saved_at": latest_saved,
        "cycle_rows": cycle_rows,
        "latest_signals": latest_rows,
        "last_but_one": lb1_rows,
        "new_live": new_found,
    }


def _publish_bundle(bundle, display_path, from_cache, status_message, is_fetching=False):
    _set_state(
        last_run=bundle.get("saved_at"),
        cycle_rows=bundle.get("cycle_rows", []),
        latest_signals=bundle.get("latest_signals", []),
        last_but_one=bundle.get("last_but_one", []),
        new_live=bundle.get("new_live", []),
        log_file=display_path,
        from_cache=from_cache,
        is_fetching=is_fetching,
        status_message=status_message,
    )


def preload_today_snapshot():
    """Load today's saved per-instrument snapshots from data/YYYY-MM-DD/<folder>/."""
    now = datetime.now(IST)
    cycle_date = now.date()
    today_str = cycle_date.strftime("%Y-%m-%d")
    display_path = os.path.join(DATA_ROOT_DIR, today_str, "<instrument_folder>", "signals.json")
    cleanup_previous_days(cycle_date)

    bundle = _collect_from_instrument_stores(cycle_date)
    if bundle["loaded_count"] == len(_get_instruments()) and bundle["cycle_rows"]:
        _publish_bundle(
            bundle,
            display_path,
            from_cache=True,
            status_message=f"Loaded snapshot from {DATA_ROOT_DIR}/ ({today_str})",
            is_fetching=False,
        )
    else:
        _set_state(
            last_run=bundle.get("saved_at"),
            cycle_rows=bundle.get("cycle_rows", []),
            latest_signals=bundle.get("latest_signals", []),
            last_but_one=bundle.get("last_but_one", []),
            new_live=bundle.get("new_live", []),
            log_file=display_path,
            from_cache=False,
            is_fetching=True,
            status_message=f"Fetching once into {os.path.join(DATA_ROOT_DIR, today_str)}/...",
        )


# ================= One-Time Daily Fetch =================
def run_once_for_today(force: bool = False):
    """Fetch once per instrument and store in data/YYYY-MM-DD/<instrument>/signals.json."""
    with _run_lock:
        now = datetime.now(IST)
        cycle_date = now.date()
        today_str = cycle_date.strftime("%Y-%m-%d")
        display_path = os.path.join(DATA_ROOT_DIR, today_str, "<instrument_folder>", "signals.json")

        cleanup_previous_days(cycle_date)

        # Every GLOBAL_INDEX instrument (including GIFT NIFTY) has its own
        # session-aware live-candle processor and is excluded from historical backfill.
        instruments = {
            key: name for key, name in _get_instruments().items()
            if not key.startswith("GLOBAL_INDEX|")
        }
        if not force:
            bundle = _collect_from_instrument_stores(cycle_date)
            if all(key in bundle.get("loaded_keys", []) for key in instruments) and bundle["cycle_rows"]:
                print(f"  [CACHE] Using saved stores in {os.path.join(DATA_ROOT_DIR, today_str)}/")
                _publish_bundle(
                    bundle,
                    display_path,
                    from_cache=True,
                    status_message=f"Using saved snapshot in {os.path.join(DATA_ROOT_DIR, today_str)}/",
                    is_fetching=False,
                )
                return get_state()

        # Process newly discovered instruments without re-fetching today's cached keys.
        instruments_to_process = []
        for key, name in instruments.items():
            existing_store = load_instrument_store(key, cycle_date, name)
            if force or not existing_store or not existing_store.get("cycle_row"):
                instruments_to_process.append((key, name))

        _set_state(
            is_fetching=True,
            status_message=f"Processing {len(instruments_to_process)} new/missing instrument(s) for {today_str}...",
        )

        print(f"\n{'='*76}")
        print(f"  SUPERTREND SINGLE FETCH  |  {now.strftime('%Y-%m-%d %H:%M:%S')}  |  ATR({ATR_PERIOD}, {MULTIPLIER})")
        print(f"{'='*76}")
        print(f"  [DIR]  Date folder: {os.path.join('.', DATA_ROOT_DIR, today_str)}")

        for inst_key, inst_name in instruments_to_process:
            inst_folder = get_instrument_folder(inst_key, cycle_date, inst_name)
            inst_file = get_instrument_signal_file(inst_key, cycle_date, inst_name)
            prior_store = load_instrument_store(inst_key, cycle_date, inst_name)
            signals = list(prior_store.get("signals", [])) if prior_store else []

            new_found_inst = []
            cycle_row = None

            for unit, mult in TIMEFRAMES:
                tf_label = f"{mult}min"
                hist_df = fetch_historical_10d(inst_key, unit, mult, cycle_date)
                intra_df = fetch_intraday(inst_key, unit, mult)

                if intra_df is None or len(intra_df) == 0:
                    cycle_row = {
                        "name": inst_name,
                        "key": inst_key,
                        "tf": tf_label,
                        "bars": 0,
                        "ltp": None,
                        "status": "NO INTRADAY DATA",
                    }
                    continue

                if hist_df is not None and len(hist_df) > 0:
                    today_start = pd.Timestamp(cycle_date)
                    combined = pd.concat(
                        [hist_df[hist_df["timestamp"] < today_start], intra_df],
                        ignore_index=True,
                    )
                else:
                    combined = intra_df

                combined = combined.sort_values("timestamp").reset_index(drop=True)
                bar_count = len(combined)
                last_price = float(combined["close"].iloc[-1])

                if bar_count < ATR_PERIOD + 5:
                    cycle_row = {
                        "name": inst_name,
                        "key": inst_key,
                        "tf": tf_label,
                        "bars": bar_count,
                        "ltp": last_price,
                        "supertrend_signal": "WARMUP",
                        "supertrend_value": None,
                        "status": "INSUFFICIENT BARS",
                    }
                    continue

                supertrend = get_supertrend_snapshot(combined)
                derived = derive_flip_signals(inst_key, inst_name, tf_label, combined)
                merge_derived_into_signals(signals, derived)

                sig = check_signal(combined)
                if sig is None:
                    cycle_row = {
                        "name": inst_name,
                        "key": inst_key,
                        "tf": tf_label,
                        "bars": bar_count,
                        "ltp": last_price,
                        **supertrend,
                        "status": f"NO SIGNAL (derived {len(derived)})",
                    }
                    continue

                is_new = append_signal(
                    signals, inst_key, inst_name, tf_label, sig, last_price, now, source="LIVE"
                )
                cycle_row = {
                    "name": inst_name,
                    "key": inst_key,
                    "tf": tf_label,
                    "bars": bar_count,
                    "ltp": last_price,
                    **supertrend,
                    "status": f"NEW {sig}" if is_new else f"{sig} (SEEN)",
                }
                if is_new:
                    new_found_inst.append({
                        "name": inst_name,
                        "timeframe": tf_label,
                        "side": sig,
                        "price": last_price,
                    })

            payload = {
                "date": today_str,
                "instrument_key": inst_key,
                "name": inst_name,
                "folder": inst_folder,
                "saved_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "signals": signals,
                "cycle_row": cycle_row,
                "new_live": new_found_inst,
            }
            save_instrument_store(inst_key, cycle_date, payload, inst_name)
            print(f"  [SAVED] {inst_file}")

        bundle = _collect_from_instrument_stores(cycle_date)
        _publish_bundle(
            bundle,
            display_path,
            from_cache=False,
            status_message=f"Saved snapshot in {os.path.join(DATA_ROOT_DIR, today_str)}/",
            is_fetching=False,
        )

        print(f"  [OK] Completed single fetch for {today_str} into {os.path.join(DATA_ROOT_DIR, today_str)}/.")
        return get_state()


def process_gift_nifty_live():
    """Update GIFT NIFTY from current-session intraday candles only.

    No historical candle API is called for this instrument. The Upstox global
    instrument metadata advertises 120-second data latency, so the watcher
    refreshes no faster than that interval.
    """
    global _gift_session_candles, _gift_session_start

    now = datetime.now(IST)
    session_start = _get_gift_nifty_session_start(now)
    if session_start is None:
        return False

    intraday_df = fetch_intraday(GIFT_NIFTY_INDEX_KEY, "minutes", "1")
    if intraday_df is None or intraday_df.empty:
        print("  [GIFT][WAIT] No current-session intraday candles returned")
        return False

    session_start_naive = session_start.replace(tzinfo=None)
    intraday_df = intraday_df[intraday_df["timestamp"] >= session_start_naive].copy()
    if intraday_df.empty:
        print("  [GIFT][WAIT] Intraday response has no candles in the active session")
        return False

    with _gift_session_lock:
        if _gift_session_start != session_start:
            _gift_session_start = session_start
            _gift_session_candles = pd.DataFrame()

        if not _gift_session_candles.empty:
            combined = pd.concat([_gift_session_candles, intraday_df], ignore_index=True)
        else:
            combined = intraday_df.copy()

        combined = (
            combined.sort_values("timestamp")
            .drop_duplicates(subset=["timestamp"], keep="last")
            .reset_index(drop=True)
        )
        _gift_session_candles = combined.copy()

    cycle_date = now.date()
    today_str = cycle_date.strftime("%Y-%m-%d")
    inst_name = "GIFT NIFTY"
    tf_label = "1min"
    prior_store = load_instrument_store(GIFT_NIFTY_INDEX_KEY, cycle_date, inst_name)
    signals = list(prior_store.get("signals", [])) if prior_store else []
    new_found = []

    bar_count = len(combined)
    last_price = float(combined["close"].iloc[-1])
    if bar_count < ATR_PERIOD + 2:
        supertrend = {"supertrend_signal": "WARMUP", "supertrend_value": None}
        status = f"LIVE WARMUP ({bar_count}/{ATR_PERIOD + 2} candles)"
    else:
        supertrend = get_supertrend_snapshot(combined)
        # All calculations use only candles collected during the current
        # continuous GIFT NIFTY session; no previous-day history is requested.
        derived = derive_flip_signals(
            GIFT_NIFTY_INDEX_KEY, inst_name, tf_label, combined
        )
        for derived_signal in derived:
            derived_signal["source"] = "LIVE_INTRADAY"
        merge_derived_into_signals(signals, derived)

        signal = check_signal(combined)
        if signal:
            signal_time = pd.Timestamp(combined["timestamp"].iloc[-1]).to_pydatetime()
            is_new = append_signal(
                signals,
                GIFT_NIFTY_INDEX_KEY,
                inst_name,
                tf_label,
                signal,
                last_price,
                signal_time,
                source="LIVE_INTRADAY",
            )
            status = f"LIVE NEW {signal}" if is_new else f"LIVE {signal} (SEEN)"
            if is_new:
                new_found.append({
                    "name": inst_name,
                    "timeframe": tf_label,
                    "side": signal,
                    "price": last_price,
                })
        else:
            status = f"LIVE (no flip; {len(derived)} session flip(s))"

    cycle_row = {
        "name": inst_name,
        "key": GIFT_NIFTY_INDEX_KEY,
        "tf": tf_label,
        "bars": bar_count,
        "ltp": last_price,
        **supertrend,
        "status": status,
    }
    payload = {
        "date": today_str,
        "instrument_key": GIFT_NIFTY_INDEX_KEY,
        "name": inst_name,
        "saved_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "data_mode": "INTRADAY_ONLY",
        "session_start": session_start.isoformat(),
        "live_candle_count": bar_count,
        "signals": signals,
        "cycle_row": cycle_row,
        "new_live": new_found,
    }
    save_instrument_store(GIFT_NIFTY_INDEX_KEY, cycle_date, payload, inst_name)

    bundle = _collect_from_instrument_stores(cycle_date)
    display_path = os.path.join(
        DATA_ROOT_DIR, today_str, "gift_nifty", "signals.json"
    )
    _publish_bundle(
        bundle,
        display_path,
        from_cache=False,
        status_message=f"GIFT NIFTY live session update: {status}",
        is_fetching=False,
    )
    print(
        f"  [GIFT][LIVE] {bar_count} session candle(s); "
        f"LTP {last_price}; {status}"
    )
    return True



def process_global_index_live(instrument_key, instrument_name, metadata):
    """Process one selected global index from intraday candles only.

    Historical backfill is intentionally disabled. The Upstox master schedule
    and latency determine when and how often this processor runs.
    """
    now = datetime.now(IST)
    session_start = _get_global_session_start(now, metadata)
    if session_start is None:
        return False

    intraday_df = fetch_intraday(instrument_key, "minutes", "1")
    if intraday_df is None or intraday_df.empty:
        print(f"  [GLOBAL][WAIT] {instrument_name}: no intraday candles returned")
        return False

    session_start_naive = session_start.replace(tzinfo=None)
    intraday_df = intraday_df[intraday_df["timestamp"] >= session_start_naive].copy()
    if intraday_df.empty:
        print(f"  [GLOBAL][WAIT] {instrument_name}: no candles in active session")
        return False

    with _global_live_lock:
        state = _global_live_states.setdefault(
            instrument_key,
            {"session_start": None, "candles": pd.DataFrame()},
        )
        if state["session_start"] != session_start:
            state["session_start"] = session_start
            state["candles"] = pd.DataFrame()

        if state["candles"].empty:
            combined = intraday_df.copy()
        else:
            combined = pd.concat([state["candles"], intraday_df], ignore_index=True)
        combined = (
            combined.sort_values("timestamp")
            .drop_duplicates(subset=["timestamp"], keep="last")
            .reset_index(drop=True)
        )
        state["candles"] = combined.copy()

    cycle_date = now.date()
    today_str = cycle_date.strftime("%Y-%m-%d")
    tf_label = "1min"
    prior_store = load_instrument_store(instrument_key, cycle_date, instrument_name)
    signals = list(prior_store.get("signals", [])) if prior_store else []
    new_found = []

    bar_count = len(combined)
    last_price = float(combined["close"].iloc[-1])
    if bar_count < ATR_PERIOD + 2:
        supertrend = {"supertrend_signal": "WARMUP", "supertrend_value": None}
        status = f"LIVE WARMUP ({bar_count}/{ATR_PERIOD + 2} candles)"
    else:
        supertrend = get_supertrend_snapshot(combined)
        derived = derive_flip_signals(
            instrument_key, instrument_name, tf_label, combined
        )
        for derived_signal in derived:
            derived_signal["source"] = "LIVE_INTRADAY"
        merge_derived_into_signals(signals, derived)

        signal = check_signal(combined)
        if signal:
            signal_time = pd.Timestamp(combined["timestamp"].iloc[-1]).to_pydatetime()
            is_new = append_signal(
                signals,
                instrument_key,
                instrument_name,
                tf_label,
                signal,
                last_price,
                signal_time,
                source="LIVE_INTRADAY",
            )
            status = f"LIVE NEW {signal}" if is_new else f"LIVE {signal} (SEEN)"
            if is_new:
                new_found.append({
                    "name": instrument_name,
                    "timeframe": tf_label,
                    "side": signal,
                    "price": last_price,
                })
        else:
            status = f"LIVE (no flip; {len(derived)} session flip(s))"

    cycle_row = {
        "name": instrument_name,
        "key": instrument_key,
        "tf": tf_label,
        "bars": bar_count,
        "ltp": last_price,
        **supertrend,
        "status": status,
    }
    payload = {
        "date": today_str,
        "instrument_key": instrument_key,
        "name": instrument_name,
        "saved_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "data_mode": "INTRADAY_ONLY",
        "session_start": session_start.isoformat(),
        "latency": metadata.get("latency"),
        "live_candle_count": bar_count,
        "signals": signals,
        "cycle_row": cycle_row,
        "new_live": new_found,
    }
    save_instrument_store(instrument_key, cycle_date, payload, instrument_name)

    bundle = _collect_from_instrument_stores(cycle_date)
    display_path = os.path.join(
        DATA_ROOT_DIR, today_str, sanitize_folder_name(instrument_name), "signals.json"
    )
    _publish_bundle(
        bundle,
        display_path,
        from_cache=False,
        status_message=f"{instrument_name} live candle update: {status}",
        is_fetching=False,
    )
    print(
        f"  [GLOBAL][LIVE] {instrument_name}: {bar_count} session candle(s); "
        f"LTP {last_price}; {status}; refresh={_global_refresh_seconds(metadata)}s"
    )
    return True


def _initial_load_and_watch_isolation_events():
    """Poll MongoDB during market hours; outside hours, bootstrap once and use the local snapshot."""
    prepared_date = None
    bootstrapped_date = None
    last_gift_refresh = 0.0
    last_global_refresh = {}

    while True:
        now = datetime.now(IST)
        today = now.date()
        today_str = today.strftime("%Y-%m-%d")

        try:
            if prepared_date != today:
                # Before 09:00, perform the once-per-day cleanup. At all other
                # times retain today's data and prune only older dated files.
                if (now.hour, now.minute) < MARKET_START:
                    _run_preopen_cleanup_once(today)
                else:
                    cleanup_previous_days(today)

                if not GLOBAL_INDEX_INSTRUMENTS:
                    try:
                        _load_selected_global_indexes()
                    except Exception as global_exc:
                        print(f"  [GLOBAL][WARN] Could not load Upstox global instrument master: {global_exc}")

                _reset_instruments_for_date(today)
                local_snapshot = _read_local_instrument_snapshot(today)
                if local_snapshot:
                    _apply_instrument_snapshot(local_snapshot, persist=False)
                    print(
                        f"  [CACHE] Loaded {len(_get_instruments())} instrument(s) "
                        f"from local event snapshot for {today_str}"
                    )
                prepared_date = today
                preload_today_snapshot()

            if _is_market_hours(now):
                # During 09:00-16:00, compare MongoDB with the local snapshot
                # at the configured interval. MongoDB operations are read-only.
                database_snapshot = load_isolation_snapshot(today_str)
                previous_signature = _loaded_event_signature
                signature_changed = (
                    _loaded_event_date != today_str
                    or database_snapshot.get("signature") != previous_signature
                )

                if signature_changed:
                    changed_keys = _apply_instrument_snapshot(database_snapshot, persist=True)
                    print(
                        f"  [MONGO] Event snapshot changed: {database_snapshot['event_count']} event(s), "
                        f"{len(database_snapshot['instruments'])} unique instrument(s)"
                    )
                else:
                    changed_keys = set()

                if bootstrapped_date != today:
                    # The first in-session read establishes today's universe
                    # before the initial Supertrend processing.
                    run_once_for_today(force=False)
                    bootstrapped_date = today
                elif changed_keys:
                    # Existing instrument stores are reused; only new/missing
                    # instruments are processed.
                    run_once_for_today(force=False)

            else:
                # Outside 09:00-16:00, never poll repeatedly. Reuse today's
                # local event snapshot when present. If the app was started
                # outside the window and today's snapshot is missing, perform
                # exactly one successful MongoDB bootstrap read, persist it,
                # and use it for the rest of the day.
                if bootstrapped_date != today:
                    if _loaded_event_date != today_str:
                        print(
                            f"  [MONGO] Outside market window; performing one-time "
                            f"bootstrap read for {today_str}"
                        )
                        database_snapshot = load_isolation_snapshot(today_str)
                        _apply_instrument_snapshot(database_snapshot, persist=True)
                        print(
                            f"  [MONGO] One-time bootstrap saved: {database_snapshot['event_count']} event(s), "
                            f"{len(database_snapshot['instruments'])} unique instrument(s)"
                        )
                    else:
                        print(
                            f"  [CACHE] Outside market window; reusing today's local "
                            f"event snapshot ({len(_get_instruments())} instrument(s))"
                        )

                    # Whether the universe came from disk or the one-time
                    # bootstrap read, process it once so the dashboard is populated.
                    run_once_for_today(force=False)
                    bootstrapped_date = today

            # GIFT NIFTY keeps its exchange-specific split-session schedule.
            # Other selected GLOBAL_INDEX instruments use the schedule and
            # latency published in Upstox's global instruments master.
            gift_session_start = _get_gift_nifty_session_start(now)
            monotonic_now = time.monotonic()
            if (
                gift_session_start is not None
                and monotonic_now - last_gift_refresh >= GIFT_NIFTY_REFRESH_SECONDS
            ):
                process_gift_nifty_live()
                last_gift_refresh = monotonic_now

            for global_key, global_name in GLOBAL_INDEX_INSTRUMENTS.items():
                metadata = GLOBAL_INDEX_METADATA.get(global_key, {})
                if not _get_global_session_start(now, metadata):
                    continue
                refresh_seconds = _global_refresh_seconds(metadata)
                previous_refresh = last_global_refresh.get(global_key, 0.0)
                if monotonic_now - previous_refresh < refresh_seconds:
                    continue
                try:
                    process_global_index_live(global_key, global_name, metadata)
                except Exception as global_exc:
                    print(f"  [GLOBAL][WARN] {global_name} processing failed: {global_exc}")
                finally:
                    last_global_refresh[global_key] = monotonic_now

        except Exception as exc:
            # If the one-time outside-hours MongoDB read fails, do not mark the
            # date bootstrapped. The next interval can retry until a snapshot
            # is successfully saved; after success, no more outside-hours reads.
            message = f"Isolation-event refresh/bootstrap failed; retaining local instrument snapshot: {exc}"
            print(f"  [MONGO][WARN] {message}")
            _set_state(is_fetching=False, status_message=message)

        time.sleep(ISOLATION_POLL_SECONDS)


# ================= Startup Reset =================
_startup_cleanup_lock = threading.Lock()
_startup_cleanup_done = False


def _clear_startup_artifacts():
    """Clear generated data and runtime cache once before starting the watcher.

    This intentionally removes only the project-managed data/ and .runtime/
    directories. Source files, configuration, virtual environments, and other
    project content are never touched.
    """
    global _startup_cleanup_done

    with _startup_cleanup_lock:
        if _startup_cleanup_done:
            return False

        for managed_path in (DATA_ROOT_DIR, LOCAL_RUNTIME_DIR):
            if os.path.islink(managed_path) or os.path.isfile(managed_path):
                os.remove(managed_path)
            elif os.path.isdir(managed_path):
                shutil.rmtree(managed_path)

        os.makedirs(DATA_ROOT_DIR, exist_ok=True)
        os.makedirs(LOCAL_RUNTIME_DIR, exist_ok=True)
        _reset_instruments_for_date(datetime.now(IST).date())
        _startup_cleanup_done = True

        print("  [CLEANUP] Startup reset completed")
        print(f"  [CLEANUP] Cleared generated directory: {DATA_ROOT_DIR}/")
        print(f"  [CLEANUP] Cleared runtime cache directory: {LOCAL_RUNTIME_DIR}/")
        return True


def start_initial_load():
    """Reset generated state, then start the MongoDB watcher from scratch."""
    _clear_startup_artifacts()
    t = threading.Thread(
        target=_initial_load_and_watch_isolation_events,
        name="isolation-event-watcher",
        daemon=True,
    )
    t.start()
    return t