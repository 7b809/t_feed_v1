"""Sequential two-leg index-option hedge booking for Upstox."""
from __future__ import annotations
import argparse, json, os, re, sys, time, uuid
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[4]
MAPPING = ROOT / ".agents/skills/index-option-instruments/config/index_mapping.json"
STATE_DIR = Path.home() / ".algoai/hedge_positions"
API = "https://api.upstox.com"
HFT = "https://api-hft.upstox.com"


def _api(method, path, token, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    host = HFT if path.startswith("/v3/order/place") else API
    req = Request(host + path, data=data, method=method, headers={
        "Authorization": "Bearer " + token, "Accept": "application/json",
        "Content-Type": "application/json", "Api-Version": "2.0"})
    try:
        with urlopen(req, timeout=15) as response:
            result = json.loads(response.read().decode())
    except HTTPError as exc:
        raise RuntimeError(f"Upstox HTTP {exc.code}: {exc.read().decode(errors='replace')[:800]}") from None
    except (URLError, TimeoutError) as exc:
        raise RuntimeError(f"Upstox request failed: {exc}") from None
    if not isinstance(result, dict) or result.get("status") == "error":
        raise RuntimeError(f"Upstox API error: {result}")
    return result


def _rows(response):
    data = response.get("data", [])
    return data if isinstance(data, list) else [data]


def validate_contracts(index, expiry, short_key, hedge_key, quantity, mapping, token=None):
    index = str(index or "").upper()
    cfg = mapping.get(index)
    if not cfg:
        raise ValueError(f"Unsupported index {index!r}. Configured indexes: {', '.join(mapping)}")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", expiry or ""):
        raise ValueError("Expiry must use YYYY-MM-DD.")
    if datetime.fromisoformat(expiry).date() < datetime.now(ZoneInfo("Asia/Kolkata")).date():
        raise ValueError("Expiry must not be in the past (Asia/Kolkata).")
    if not isinstance(quantity, int) or quantity <= 0:
        raise ValueError("Quantity must be a positive integer.")
    pattern = r"[A-Z0-9_]+\|[A-Za-z0-9._-]+"
    if not re.fullmatch(pattern, short_key or "") or not re.fullmatch(pattern, hedge_key or ""):
        raise ValueError("Use exact Upstox instrument keys in SEGMENT|IDENTIFIER format.")
    if short_key == hedge_key:
        raise ValueError("Short and hedge instrument keys must differ.")
    if not token:
        return {"underlying": cfg["instrument_key"], "short": {"instrument_key": short_key},
                "hedge": {"instrument_key": hedge_key}}
    query = urlencode({"instrument_key": cfg["instrument_key"], "expiry_date": expiry})
    contracts = _rows(_api("GET", "/v2/option/contract?" + query, token))
    lookup = {str(row.get("instrument_key") or ""): row for row in contracts}
    short, hedge = lookup.get(short_key), lookup.get(hedge_key)
    if not short or not hedge:
        raise ValueError("Both option keys must be returned by Upstox for the selected index and expiry.")
    for label, row in (("short", short), ("hedge", hedge)):
        if str(row.get("expiry") or "")[:10] != expiry:
            raise ValueError(f"{label} contract expiry does not match {expiry}.")
        if str(row.get("instrument_type") or "").upper() not in {"CE", "PE"}:
            raise ValueError(f"{label} contract is not a CE/PE option.")
    if str(short["instrument_type"]).upper() != str(hedge["instrument_type"]).upper():
        raise ValueError("Short and hedge legs must have the same option type.")
    short_lot, hedge_lot = int(short.get("lot_size") or 0), int(hedge.get("lot_size") or 0)
    if short_lot and hedge_lot and short_lot != hedge_lot:
        raise ValueError("Short and hedge contract lot sizes differ.")
    lot_size = short_lot or hedge_lot
    if lot_size and quantity % lot_size:
        raise ValueError(f"Quantity {quantity} must be a multiple of contract lot size {lot_size}.")
    short_strike = float(short.get("strike_price") or 0)
    hedge_strike = float(hedge.get("strike_price") or 0)
    option_type = str(short["instrument_type"]).upper()
    if short_strike == hedge_strike:
        raise ValueError("Short and hedge strikes must differ.")
    if option_type == "CE" and hedge_strike <= short_strike:
        raise ValueError("For a call credit spread, hedge CE strike must be above the short CE strike.")
    if option_type == "PE" and hedge_strike >= short_strike:
        raise ValueError("For a put credit spread, hedge PE strike must be below the short PE strike.")
    return {"underlying": cfg["instrument_key"], "short": short, "hedge": hedge}


def _place(token, instrument, side, qty, product, order_type, price, tag):
    payload = {"quantity": qty, "product": product, "validity": "DAY",
        "price": float(price) if order_type == "LIMIT" else 0, "tag": tag[:40],
        "instrument_token": instrument, "order_type": order_type,
        "transaction_type": side, "disclosed_quantity": 0, "trigger_price": 0,
        "is_amo": False, "slice": False}
    result = _api("POST", "/v3/order/place", token, payload)
    ids = (result.get("data") or {}).get("order_ids") or []
    if not ids:
        raise RuntimeError(f"Upstox did not return an order ID: {result}")
    return str(ids[0])


def _order_state(token, order_id, wait):
    deadline, latest = time.monotonic() + wait, {}
    terminal = {"complete", "completed", "rejected", "cancelled", "canceled"}
    while True:
        rows = _rows(_api("GET", "/v2/order/details?" + urlencode({"order_id": order_id}), token))
        if rows:
            latest = rows[-1]
        status = str(latest.get("status") or "").lower()
        if status in terminal or time.monotonic() >= deadline:
            break
        time.sleep(1)
    return {"order_id": order_id, "status": str(latest.get("status") or "unknown"),
        "quantity": int(latest.get("quantity") or 0),
        "filled_quantity": int(latest.get("filled_quantity") or 0),
        "average_price": float(latest.get("average_price") or 0),
        "status_message": latest.get("status_message")}


def _cancel(token, order_id):
    _api("DELETE", "/v2/order/cancel?" + urlencode({"order_id": order_id}), token)


def _save(state):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(STATE_DIR, 0o700)
    path = STATE_DIR / (state["position_id"] + ".json")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _load(position_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", position_id or ""):
        raise ValueError("Invalid --position-id.")
    path = STATE_DIR / (position_id + ".json")
    if not path.is_file():
        raise ValueError("Stored spread not found: " + position_id)
    return json.loads(path.read_text(encoding="utf-8"))


def spread_metrics(short_price, hedge_price, width, quantity):
    credit = short_price - hedge_price
    return {"net_credit_points": round(credit, 4),
        "net_credit_amount": round(credit * quantity, 2),
        "max_profit_amount": round(credit * quantity, 2),
        "max_loss_amount": round(max(0.0, width - credit) * quantity, 2),
        "charges_included": False}


def _pnl(state, short_exit, hedge_exit):
    if not hedge_exit:
        return None
    short_entry = state.get("short_entry") or {}
    hedge_entry = state.get("hedge_entry") or {}
    s0 = float(short_entry.get("average_price") or 0)
    h0 = float(hedge_entry.get("average_price") or 0)
    s1 = float(short_exit.get("average_price") or 0)
    h1 = float(hedge_exit.get("average_price") or 0)
    qty = min(int(short_exit.get("filled_quantity") or 0),
              int(hedge_exit.get("filled_quantity") or 0))
    if not all((s0, h0, s1, h1, qty)):
        return None
    short_pnl, hedge_pnl = (s0 - s1) * qty, (h1 - h0) * qty
    return {"matched_quantity": qty, "short_leg_pnl": round(short_pnl, 2),
        "hedge_leg_pnl": round(hedge_pnl, 2),
        "combined_pnl": round(short_pnl + hedge_pnl, 2), "charges_included": False}


def run(args):
    mapping = json.loads(MAPPING.read_text(encoding="utf-8"))
    token = os.environ.get("UPSTOX_ACCESS_TOKEN", "").strip()
    live = bool(args.execute)
    if live and not token:
        raise RuntimeError("UPSTOX_ACCESS_TOKEN unavailable; live execution blocked.")
    if live and not args.allow_write:
        raise ValueError("Live execution requires both --execute and --allow-write.")
    if args.force_order and not live:
        raise ValueError("--force-order requires --execute --allow-write.")

    if args.operation == "ENTRY":
        if not all((args.index, args.expiry, args.short_instrument_key,
                    args.hedge_instrument_key, args.quantity)):
            raise ValueError("ENTRY requires --index, --expiry, both instrument keys and --quantity.")
        contracts = validate_contracts(args.index, args.expiry, args.short_instrument_key,
            args.hedge_instrument_key, args.quantity, mapping, token if live else None)
        short_key, hedge_key = args.short_instrument_key, args.hedge_instrument_key
        if not live:
            return {"status": "preview", "operation": "ENTRY", "dry_run": True,
                "force_order": False, "quantity": args.quantity,
                "sequence": [{"side": "BUY", "instrument_key": hedge_key},
                             {"side": "SELL", "instrument_key": short_key}],
                "message": "No orders submitted. Use --execute --allow-write for live orders."}
        pid = args.position_id or uuid.uuid4().hex[:16]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", pid):
            raise ValueError("--position-id may contain only letters, numbers, underscore and hyphen (max 80 chars).")
        if (STATE_DIR / (pid + ".json")).exists():
            raise ValueError("This --position-id already exists; choose a new ID.")
        tag = "hedge-" + pid[:20]
        hedge_id = None
        try:
            hedge_id = _place(token, hedge_key, "BUY", args.quantity, args.product,
                              args.order_type, args.hedge_price, tag)
            hedge = _order_state(token, hedge_id, args.poll_seconds)
        except Exception as exc:
            hedge = {"order_id": None, "status": "rejected", "quantity": args.quantity,
                     "filled_quantity": 0, "average_price": 0, "error": str(exc)}
            if not args.force_order:
                return {"status": "blocked", "operation": "ENTRY", "dry_run": False,
                    "force_order": False, "hedge_order": hedge,
                    "message": "Hedge order was rejected; short SELL was not submitted."}
        if hedge_id and hedge["status"].lower() not in {"complete", "completed", "rejected", "cancelled", "canceled"} and not args.force_order:
            _cancel(token, hedge_id)
            hedge = _order_state(token, hedge_id, 3)
            if hedge["status"].lower() not in {"complete", "completed", "rejected", "cancelled", "canceled"}:
                pending_state = {"position_id": pid, "index": args.index.upper(), "expiry": args.expiry,
                    "short_instrument_key": short_key, "hedge_instrument_key": hedge_key,
                    "product": args.product, "short_entry": None, "hedge_entry": hedge,
                    "short_order_id": None, "hedge_order_id": hedge_id,
                    "short_open_quantity": 0, "hedge_open_quantity": hedge["filled_quantity"],
                    "open_quantity": 0, "status": "pending_reconciliation"}
                _save(pending_state)
                return {"status": "blocked", "operation": "ENTRY", "dry_run": False,
                    "force_order": False, "position_id": pid, "hedge_order": hedge,
                    "message": "Hedge cancellation is not confirmed; short order withheld. Reconcile the pending order and broker position before EXIT."}
        hedge_filled = hedge["filled_quantity"]
        if hedge_filled <= 0 and not args.force_order:
            return {"status": "blocked", "operation": "ENTRY", "dry_run": False,
                "force_order": False, "position_id": pid, "hedge_order": hedge,
                "message": "No confirmed hedge fill; short SELL was not submitted."}
        short_qty = args.quantity if args.force_order else hedge_filled
        short_id = None
        try:
            short_id = _place(token, short_key, "SELL", short_qty, args.product,
                              args.order_type, args.short_price, tag)
            short = _order_state(token, short_id, args.poll_seconds)
        except Exception as exc:
            short = {"order_id": None, "status": "rejected", "quantity": short_qty,
                     "filled_quantity": 0, "average_price": 0, "error": str(exc)}
        if short_id and short["status"].lower() not in {"complete", "completed", "rejected", "cancelled", "canceled"} and not args.force_order:
            _cancel(token, short_id)
            short = _order_state(token, short_id, 3)
            if short["status"].lower() not in {"complete", "completed", "rejected", "cancelled", "canceled"}:
                state = {"position_id": pid, "index": args.index.upper(), "expiry": args.expiry,
                    "short_instrument_key": short_key, "hedge_instrument_key": hedge_key,
                    "product": args.product, "short_entry": short, "hedge_entry": hedge,
                    "short_order_id": short_id, "hedge_order_id": hedge_id,
                    "short_open_quantity": short["filled_quantity"],
                    "hedge_open_quantity": hedge_filled, "open_quantity": min(short["filled_quantity"], hedge_filled),
                    "status": "pending_reconciliation"}
                _save(state)
                return {"status": "partial", "operation": "ENTRY", "dry_run": False,
                    "force_order": False, "position_id": pid, "hedge_order": hedge,
                    "short_order": short, "matched_quantity": state["open_quantity"],
                    "message": "Short cancellation is not confirmed; hedge was left open. Reconcile both orders before another action."}
        short_filled = short["filled_quantity"]
        matched = min(hedge_filled, short_filled)
        excess = max(0, hedge_filled - matched)
        unwind = None
        if excess:
            try:
                unwind_id = _place(token, hedge_key, "SELL", excess, args.product, "MARKET", 0, tag)
                unwind = _order_state(token, unwind_id, args.poll_seconds)
            except Exception as exc:
                unwind = {"order_id": None, "status": "rejected", "quantity": excess,
                          "filled_quantity": 0, "average_price": 0, "error": str(exc)}
        hedge_remaining = max(0, hedge_filled - (unwind or {}).get("filled_quantity", 0))
        state = {"position_id": pid, "index": args.index.upper(), "expiry": args.expiry,
            "short_instrument_key": short_key, "hedge_instrument_key": hedge_key,
            "product": args.product, "short_entry": short, "hedge_entry": hedge,
            "short_order_id": short_id, "hedge_order_id": hedge_id,
            "short_open_quantity": short_filled, "hedge_open_quantity": hedge_remaining,
            "open_quantity": min(short_filled, hedge_remaining),
            "status": "open" if matched else "unmatched_or_flat",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        width = abs(float(contracts["short"].get("strike_price") or 0) -
                    float(contracts["hedge"].get("strike_price") or 0))
        if matched and width and short["average_price"] and hedge["average_price"]:
            state["entry_metrics"] = spread_metrics(short["average_price"],
                hedge["average_price"], width, matched)
        _save(state)
        return {"status": "success" if matched else "partial", "operation": "ENTRY",
            "dry_run": False, "force_order": bool(args.force_order), "position_id": pid,
            "hedge_order": hedge, "short_order": short, "matched_quantity": matched,
            "short_open_quantity": state["short_open_quantity"],
            "hedge_open_quantity": state["hedge_open_quantity"],
            "unwound_excess_hedge": unwind, "risk_metrics": state.get("entry_metrics"),
            "message": "Review both broker fills and any unmatched exposure."}

    if args.operation == "EXIT":
        if not args.position_id:
            raise ValueError("EXIT requires --position-id from ENTRY.")
        state = _load(args.position_id)
        short_qty_open = int(state.get("short_open_quantity", state.get("open_quantity", 0)) or 0)
        hedge_qty_open = int(state.get("hedge_open_quantity", state.get("open_quantity", 0)) or 0)
        if short_qty_open <= 0 and hedge_qty_open <= 0:
            raise ValueError("Stored spread has no open leg quantity.")
        if not live:
            return {"status": "preview", "operation": "EXIT", "dry_run": True,
                "force_order": False, "position_id": args.position_id, "short_quantity": short_qty_open, "hedge_quantity": hedge_qty_open,
                "sequence": [{"side": "BUY", "instrument_key": state["short_instrument_key"]},
                             {"side": "SELL", "instrument_key": state["hedge_instrument_key"]}],
                "message": "No orders submitted. Use --execute --allow-write for live orders."}
        tag = "hedge-" + args.position_id[:20]
        short_exit = {"filled_quantity": 0, "average_price": 0, "status": "not_submitted"}
        if short_qty_open:
            try:
                short_id = _place(token, state["short_instrument_key"], "BUY", short_qty_open,
                    state["product"], args.order_type, args.short_price, tag)
                short_exit = _order_state(token, short_id, args.poll_seconds)
            except Exception as exc:
                short_exit = {"order_id": None, "status": "rejected", "quantity": short_qty_open,
                              "filled_quantity": 0, "average_price": 0, "error": str(exc)}
            if short_exit.get("order_id") and short_exit["status"].lower() not in {"complete", "completed", "rejected", "cancelled", "canceled"} and not args.force_order:
                _cancel(token, short_id)
                short_exit = _order_state(token, short_id, 3)
        hedge_qty = hedge_qty_open if args.force_order or short_qty_open == 0 else min(hedge_qty_open, short_exit["filled_quantity"])
        hedge_exit = None
        if hedge_qty:
            try:
                hedge_id = _place(token, state["hedge_instrument_key"], "SELL", hedge_qty,
                    state["product"], args.order_type, args.hedge_price, tag)
                hedge_exit = _order_state(token, hedge_id, args.poll_seconds)
            except Exception as exc:
                hedge_exit = {"order_id": None, "status": "rejected", "quantity": hedge_qty,
                              "filled_quantity": 0, "average_price": 0, "error": str(exc)}
        state["short_open_quantity"] = max(0, short_qty_open - short_exit["filled_quantity"])
        state["hedge_open_quantity"] = max(0, hedge_qty_open - (hedge_exit or {}).get("filled_quantity", 0))
        state["open_quantity"] = min(state["short_open_quantity"], state["hedge_open_quantity"])
        state["last_exit"] = {"short": short_exit, "hedge": hedge_exit}
        tranche_pnl = _pnl(state, short_exit, hedge_exit)
        if tranche_pnl:
            state["realized_pnl_total"] = round(float(state.get("realized_pnl_total") or 0) + tranche_pnl["combined_pnl"], 2)
        state["status"] = "closed" if state["short_open_quantity"] == 0 and state["hedge_open_quantity"] == 0 else "partially_closed"
        _save(state)
        return {"status": "success" if state["short_open_quantity"] == 0 and state["hedge_open_quantity"] == 0 else "partial",
            "operation": "EXIT", "dry_run": False, "force_order": bool(args.force_order),
            "position_id": args.position_id, "short_exit": short_exit,
            "hedge_exit": hedge_exit, "remaining_quantity": state["open_quantity"],
            "short_open_quantity": state["short_open_quantity"], "hedge_open_quantity": state["hedge_open_quantity"],
            "realized_pnl_before_charges": tranche_pnl,
            "cumulative_realized_pnl_before_charges": state.get("realized_pnl_total"),
            "message": "Verify remaining quantities against the Upstox positions book."}
    raise ValueError("Unsupported operation.")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--operation", choices=["ENTRY", "EXIT"], required=True)
    p.add_argument("--index"); p.add_argument("--expiry")
    p.add_argument("--short-instrument-key"); p.add_argument("--hedge-instrument-key")
    p.add_argument("--quantity", type=int); p.add_argument("--position-id")
    p.add_argument("--product", choices=["I", "D"], default="I")
    p.add_argument("--order-type", choices=["MARKET", "LIMIT"], default="MARKET")
    p.add_argument("--short-price", type=float, default=0); p.add_argument("--hedge-price", type=float, default=0)
    p.add_argument("--poll-seconds", type=int, default=8)
    p.add_argument("--execute", action="store_true"); p.add_argument("--allow-write", action="store_true")
    p.add_argument("--force-order", action="store_true")
    args = p.parse_args()
    try:
        if not 1 <= args.poll_seconds <= 60:
            raise ValueError("--poll-seconds must be between 1 and 60.")
        if args.order_type == "LIMIT" and (args.short_price <= 0 or args.hedge_price <= 0):
            raise ValueError("LIMIT orders require positive --short-price and --hedge-price.")
        result = run(args)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["status"] in {"preview", "success"} else 2
    except Exception as exc:
        print(json.dumps({"status": "error", "operation": args.operation,
            "dry_run": not args.execute, "force_order": args.force_order,
            "action_taken": bool(args.execute), "action_may_have_occurred": bool(args.execute), "error": str(exc)}, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
