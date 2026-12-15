"""Sequential two-leg index-option hedge booking using the official Upstox Python SDK."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[4]
MAPPING = ROOT / ".agents/skills/index-option-instruments/config/index_mapping.json"
STATE_DIR = Path.home() / ".algoai/hedge_positions"
UPSTOX_HELPERS = ROOT / ".agents/skills/upstox/scripts"
if str(UPSTOX_HELPERS) not in sys.path:
    sys.path.insert(0, str(UPSTOX_HELPERS))

ACTION_STATE = {"order_submission_attempted": False, "order_accepted": False}


def _plain(value):
    """Convert SDK response models into ordinary JSON-compatible values."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    converter = getattr(value, "to_dict", None)
    if callable(converter):
        return _plain(converter())
    attrs = getattr(value, "__dict__", None)
    if isinstance(attrs, dict):
        return {key: _plain(item) for key, item in attrs.items() if not key.startswith("_")}
    return str(value)


def _response_data(response):
    plain = _plain(response)
    if isinstance(plain, dict):
        return plain.get("data", plain)
    return plain


def _sdk_error(exc):
    """Preserve Upstox SDK error details and explain Cloudflare 1010 safely."""
    status = getattr(exc, "status", None)
    body = getattr(exc, "body", None)
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    detail = body
    if isinstance(body, str):
        try:
            detail = json.loads(body)
        except json.JSONDecodeError:
            detail = body[:1200]
    if isinstance(detail, dict) and (
        detail.get("error_code") == 1010
        or detail.get("error_name") == "browser_signature_banned"
    ):
        return (
            "Upstox/Cloudflare blocked this SDK request with Error 1010 "
            "(browser_signature_banned). The request was not retried. "
            "Do not retry repeatedly; contact Upstox API support and provide "
            f"Cloudflare Ray ID {detail.get('ray_id') or 'not supplied'}."
        )
    if status:
        return f"Upstox SDK HTTP {status}: {detail}"
    return f"{type(exc).__name__}: {detail or str(exc)}"


def _client():
    """Use the project's shared Upstox SDK client/token manager."""
    try:
        from upstox_helpers import get_client
        return get_client()
    except ImportError as exc:
        raise RuntimeError(
            "The official upstox_client SDK and shared upstox_helpers are required."
        ) from exc


def _contract_rows(client, underlying, expiry):
    import upstox_client

    response = upstox_client.OptionsApi(client).get_option_contracts(
        underlying, expiry_date=expiry
    )
    data = _response_data(response)
    if isinstance(data, dict):
        data = data.get("data", data.get("contracts", []))
    if not isinstance(data, list):
        raise ValueError("Upstox SDK option-contract response did not contain a contract list.")
    return [row for row in (_plain(item) for item in data) if isinstance(row, dict)]


def validate_contracts(index, expiry, short_key, hedge_key, quantity, mapping, client=None):
    index = str(index or "").upper()
    cfg = mapping.get(index)
    if not cfg:
        raise ValueError(f"Unsupported index {index!r}. Configured indexes: {', '.join(mapping)}")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", expiry or ""):
        raise ValueError("Expiry must use YYYY-MM-DD.")
    expiry_date = datetime.strptime(expiry, "%Y-%m-%d").date()
    if expiry_date < datetime.now(ZoneInfo("Asia/Kolkata")).date():
        raise ValueError("Expiry must not be in the past (Asia/Kolkata).")
    if not isinstance(quantity, int) or quantity <= 0:
        raise ValueError("Quantity must be a positive integer.")
    pattern = r"[A-Z0-9_]+\|[A-Za-z0-9._-]+"
    if not re.fullmatch(pattern, short_key or "") or not re.fullmatch(pattern, hedge_key or ""):
        raise ValueError("Use exact Upstox instrument keys in SEGMENT|IDENTIFIER format.")
    if short_key == hedge_key:
        raise ValueError("Short and hedge instrument keys must differ.")
    if client is None:
        return {"underlying": cfg["instrument_key"],
                "short": {"instrument_key": short_key},
                "hedge": {"instrument_key": hedge_key}}

    contracts = _contract_rows(client, cfg["instrument_key"], expiry)
    lookup = {str(row.get("instrument_key") or ""): row for row in contracts}
    short, hedge = lookup.get(short_key), lookup.get(hedge_key)
    if not short or not hedge:
        raise ValueError("Both option keys must be returned by Upstox for the selected index and expiry.")
    for label, row in (("short", short), ("hedge", hedge)):
        if str(row.get("expiry") or "")[:10] != expiry:
            raise ValueError(f"{label} contract expiry does not match {expiry}.")
        if str(row.get("instrument_type") or "").upper() not in {"CE", "PE"}:
            raise ValueError(f"{label} contract is not a CE/PE option.")
    option_type = str(short["instrument_type"]).upper()
    if option_type != str(hedge["instrument_type"]).upper():
        raise ValueError("Short and hedge legs must have the same option type.")
    short_lot = int(short.get("lot_size") or 0)
    hedge_lot = int(hedge.get("lot_size") or 0)
    if short_lot and hedge_lot and short_lot != hedge_lot:
        raise ValueError("Short and hedge contract lot sizes differ.")
    lot_size = short_lot or hedge_lot
    if lot_size and quantity % lot_size:
        raise ValueError(f"Quantity {quantity} must be a multiple of contract lot size {lot_size}.")
    short_strike = float(short.get("strike_price") or 0)
    hedge_strike = float(hedge.get("strike_price") or 0)
    if short_strike == hedge_strike:
        raise ValueError("Short and hedge strikes must differ.")
    if option_type == "CE" and hedge_strike <= short_strike:
        raise ValueError("For a call credit spread, hedge CE strike must be above the short CE strike.")
    if option_type == "PE" and hedge_strike >= short_strike:
        raise ValueError("For a put credit spread, hedge PE strike must be below the short PE strike.")
    return {"underlying": cfg["instrument_key"], "short": short, "hedge": hedge}


def _place(client, instrument, side, qty, product, order_type, price, tag):
    import upstox_client

    body = upstox_client.PlaceOrderV3Request(
        quantity=qty,
        product=product,
        validity="DAY",
        price=float(price) if order_type == "LIMIT" else 0.0,
        tag=tag[:40],
        instrument_token=instrument,
        order_type=order_type,
        transaction_type=side,
        disclosed_quantity=0,
        trigger_price=0.0,
        is_amo=False,
        slice=False,
    )
    ACTION_STATE["order_submission_attempted"] = True
    response = upstox_client.OrderApiV3(client).place_order(body)
    data = _response_data(response)
    ids = data.get("order_ids") if isinstance(data, dict) else None
    if not ids:
        raise RuntimeError(f"Upstox SDK returned no order ID: {_plain(response)}")
    ACTION_STATE["order_accepted"] = True
    return str(ids[0])


def _order_state(client, order_id, wait):
    import upstox_client

    api = upstox_client.OrderApi(client)
    deadline = time.monotonic() + wait
    latest = {}
    terminal = {"complete", "completed", "rejected", "cancelled", "canceled"}
    while True:
        response = api.get_order_status(order_id=order_id)
        data = _response_data(response)
        if isinstance(data, list):
            latest = _plain(data[-1]) if data else {}
        elif isinstance(data, dict):
            latest = data
        status = str(latest.get("status") or "").lower()
        if status in terminal or time.monotonic() >= deadline:
            break
        time.sleep(1)
    return {
        "order_id": order_id,
        "status": str(latest.get("status") or "unknown"),
        "quantity": int(latest.get("quantity") or 0),
        "filled_quantity": int(latest.get("filled_quantity") or 0),
        "average_price": float(latest.get("average_price") or 0),
        "status_message": latest.get("status_message"),
    }


def _cancel(client, order_id):
    import upstox_client
    return upstox_client.OrderApiV3(client).cancel_order(order_id)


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
    return {
        "net_credit_points": round(credit, 4),
        "net_credit_amount": round(credit * quantity, 2),
        "max_profit_amount": round(credit * quantity, 2),
        "max_loss_amount": round(max(0.0, width - credit) * quantity, 2),
        "charges_included": False,
    }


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
    short_pnl = (s0 - s1) * qty
    hedge_pnl = (h1 - h0) * qty
    return {
        "matched_quantity": qty,
        "short_leg_pnl": round(short_pnl, 2),
        "hedge_leg_pnl": round(hedge_pnl, 2),
        "combined_pnl": round(short_pnl + hedge_pnl, 2),
        "charges_included": False,
    }


def run(args):
    ACTION_STATE.update(order_submission_attempted=False, order_accepted=False)
    mapping = json.loads(MAPPING.read_text(encoding="utf-8"))
    live = bool(args.execute)
    if args.force_order and not live:
        raise ValueError("--force-order requires --execute --allow-write.")
    client = _client() if live else None
    if live and not args.allow_write:
        raise ValueError("Live execution requires both --execute and --allow-write.")

    if args.operation == "ENTRY":
        if not all((args.index, args.expiry, args.short_instrument_key,
                    args.hedge_instrument_key, args.quantity)):
            raise ValueError("ENTRY requires --index, --expiry, both instrument keys and --quantity.")
        contracts = validate_contracts(
            args.index, args.expiry, args.short_instrument_key,
            args.hedge_instrument_key, args.quantity, mapping, client=client
        )
        short_key, hedge_key = args.short_instrument_key, args.hedge_instrument_key
        if not live:
            return {
                "status": "preview", "operation": "ENTRY", "dry_run": True,
                "force_order": False, "quantity": args.quantity,
                "sequence": [{"side": "BUY", "instrument_key": hedge_key},
                             {"side": "SELL", "instrument_key": short_key}],
                "message": "No orders submitted. Use --execute --allow-write for live orders.",
            }
        pid = args.position_id or uuid.uuid4().hex[:16]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", pid):
            raise ValueError("--position-id may contain only letters, numbers, underscore and hyphen (max 80 chars).")
        if (STATE_DIR / (pid + ".json")).exists():
            raise ValueError("This --position-id already exists; choose a new ID.")
        tag = "hedge-" + pid[:20]
        hedge_id = None
        try:
            hedge_id = _place(client, hedge_key, "BUY", args.quantity, args.product,
                              args.order_type, args.hedge_price, tag)
            hedge = _order_state(client, hedge_id, args.poll_seconds)
        except Exception as exc:
            hedge = {"order_id": hedge_id, "status": "unknown", "quantity": args.quantity,
                     "filled_quantity": 0, "average_price": 0, "error": _sdk_error(exc)}
            if not args.force_order:
                return {
                    "status": "blocked", "operation": "ENTRY", "dry_run": False,
                    "force_order": False, "hedge_order": hedge,
                    "message": "Hedge order outcome could not be confirmed; short SELL was not submitted. Check the Upstox order book before taking further action.",
                }
        if hedge_id and hedge["status"].lower() not in {"complete", "completed", "rejected", "cancelled", "canceled"} and not args.force_order:
            _cancel(client, hedge_id)
            hedge = _order_state(client, hedge_id, 3)
            if hedge["status"].lower() not in {"complete", "completed", "rejected", "cancelled", "canceled"}:
                pending_state = {
                    "position_id": pid, "index": args.index.upper(), "expiry": args.expiry,
                    "short_instrument_key": short_key, "hedge_instrument_key": hedge_key,
                    "product": args.product, "short_entry": None, "hedge_entry": hedge,
                    "short_order_id": None, "hedge_order_id": hedge_id,
                    "short_open_quantity": 0, "hedge_open_quantity": hedge["filled_quantity"],
                    "open_quantity": 0, "status": "pending_reconciliation",
                }
                _save(pending_state)
                return {
                    "status": "blocked", "operation": "ENTRY", "dry_run": False,
                    "force_order": False, "position_id": pid, "hedge_order": hedge,
                    "message": "Hedge cancellation is not confirmed; short order withheld. Reconcile the pending order and broker position before EXIT.",
                }
        hedge_filled = hedge["filled_quantity"]
        if hedge_filled <= 0 and not args.force_order:
            return {
                "status": "blocked", "operation": "ENTRY", "dry_run": False,
                "force_order": False, "position_id": pid, "hedge_order": hedge,
                "message": "No confirmed hedge fill; short SELL was not submitted.",
            }
        short_qty = args.quantity if args.force_order else hedge_filled
        short_id = None
        try:
            short_id = _place(client, short_key, "SELL", short_qty, args.product,
                              args.order_type, args.short_price, tag)
            short = _order_state(client, short_id, args.poll_seconds)
        except Exception as exc:
            short = {"order_id": short_id, "status": "unknown", "quantity": short_qty,
                     "filled_quantity": 0, "average_price": 0, "error": _sdk_error(exc)}
        if short_id and short["status"].lower() not in {"complete", "completed", "rejected", "cancelled", "canceled"} and not args.force_order:
            _cancel(client, short_id)
            short = _order_state(client, short_id, 3)
            if short["status"].lower() not in {"complete", "completed", "rejected", "cancelled", "canceled"}:
                state = {
                    "position_id": pid, "index": args.index.upper(), "expiry": args.expiry,
                    "short_instrument_key": short_key, "hedge_instrument_key": hedge_key,
                    "product": args.product, "short_entry": short, "hedge_entry": hedge,
                    "short_order_id": short_id, "hedge_order_id": hedge_id,
                    "short_open_quantity": short["filled_quantity"],
                    "hedge_open_quantity": hedge_filled,
                    "open_quantity": min(short["filled_quantity"], hedge_filled),
                    "status": "pending_reconciliation",
                }
                _save(state)
                return {
                    "status": "partial", "operation": "ENTRY", "dry_run": False,
                    "force_order": False, "position_id": pid, "hedge_order": hedge,
                    "short_order": short, "matched_quantity": state["open_quantity"],
                    "message": "Short cancellation is not confirmed; hedge was left open. Reconcile both orders before another action.",
                }
        short_filled = short["filled_quantity"]
        matched = min(hedge_filled, short_filled)
        excess = max(0, hedge_filled - matched)
        unwind = None
        if excess:
            try:
                unwind_id = _place(client, hedge_key, "SELL", excess, args.product, "MARKET", 0, tag)
                unwind = _order_state(client, unwind_id, args.poll_seconds)
            except Exception as exc:
                unwind = {"order_id": None, "status": "rejected", "quantity": excess,
                          "filled_quantity": 0, "average_price": 0, "error": _sdk_error(exc)}
        hedge_remaining = max(0, hedge_filled - (unwind or {}).get("filled_quantity", 0))
        state = {
            "position_id": pid, "index": args.index.upper(), "expiry": args.expiry,
            "short_instrument_key": short_key, "hedge_instrument_key": hedge_key,
            "product": args.product, "short_entry": short, "hedge_entry": hedge,
            "short_order_id": short_id, "hedge_order_id": hedge_id,
            "short_open_quantity": short_filled, "hedge_open_quantity": hedge_remaining,
            "open_quantity": min(short_filled, hedge_remaining),
            "status": "open" if matched else "unmatched_or_flat",
            "created_at": datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(),
        }
        width = abs(float(contracts["short"].get("strike_price") or 0) -
                    float(contracts["hedge"].get("strike_price") or 0))
        if matched and width and short["average_price"] and hedge["average_price"]:
            state["entry_metrics"] = spread_metrics(
                short["average_price"], hedge["average_price"], width, matched
            )
        _save(state)
        return {
            "status": "success" if matched else "partial", "operation": "ENTRY",
            "dry_run": False, "force_order": bool(args.force_order), "position_id": pid,
            "hedge_order": hedge, "short_order": short, "matched_quantity": matched,
            "short_open_quantity": state["short_open_quantity"],
            "hedge_open_quantity": state["hedge_open_quantity"],
            "unwound_excess_hedge": unwind, "risk_metrics": state.get("entry_metrics"),
            "message": "Review both broker fills and any unmatched exposure.",
        }

    if args.operation == "EXIT":
        if not args.position_id:
            raise ValueError("EXIT requires --position-id from ENTRY.")
        state = _load(args.position_id)
        short_qty_open = int(state.get("short_open_quantity", state.get("open_quantity", 0)) or 0)
        hedge_qty_open = int(state.get("hedge_open_quantity", state.get("open_quantity", 0)) or 0)
        if short_qty_open <= 0 and hedge_qty_open <= 0:
            raise ValueError("Stored spread has no open leg quantity.")
        if not live:
            return {
                "status": "preview", "operation": "EXIT", "dry_run": True,
                "force_order": False, "position_id": args.position_id,
                "short_quantity": short_qty_open, "hedge_quantity": hedge_qty_open,
                "sequence": [{"side": "BUY", "instrument_key": state["short_instrument_key"]},
                             {"side": "SELL", "instrument_key": state["hedge_instrument_key"]}],
                "message": "No orders submitted. Use --execute --allow-write for live orders.",
            }
        tag = "hedge-" + args.position_id[:20]
        short_exit = {"filled_quantity": 0, "average_price": 0, "status": "not_submitted"}
        if short_qty_open:
            try:
                short_id = _place(client, state["short_instrument_key"], "BUY", short_qty_open,
                                  state["product"], args.order_type, args.short_price, tag)
                short_exit = _order_state(client, short_id, args.poll_seconds)
            except Exception as exc:
                short_exit = {"order_id": None, "status": "unknown", "quantity": short_qty_open,
                              "filled_quantity": 0, "average_price": 0, "error": _sdk_error(exc)}
            if short_exit.get("order_id") and short_exit["status"].lower() not in {"complete", "completed", "rejected", "cancelled", "canceled"} and not args.force_order:
                _cancel(client, short_exit["order_id"])
                short_exit = _order_state(client, short_exit["order_id"], 3)
        hedge_qty = hedge_qty_open if args.force_order or short_qty_open == 0 else min(
            hedge_qty_open, short_exit["filled_quantity"]
        )
        hedge_exit = None
        if hedge_qty:
            try:
                hedge_id = _place(client, state["hedge_instrument_key"], "SELL", hedge_qty,
                                  state["product"], args.order_type, args.hedge_price, tag)
                hedge_exit = _order_state(client, hedge_id, args.poll_seconds)
            except Exception as exc:
                hedge_exit = {"order_id": None, "status": "unknown", "quantity": hedge_qty,
                              "filled_quantity": 0, "average_price": 0, "error": _sdk_error(exc)}
        state["short_open_quantity"] = max(0, short_qty_open - short_exit["filled_quantity"])
        state["hedge_open_quantity"] = max(
            0, hedge_qty_open - (hedge_exit or {}).get("filled_quantity", 0)
        )
        state["open_quantity"] = min(state["short_open_quantity"], state["hedge_open_quantity"])
        state["last_exit"] = {"short": short_exit, "hedge": hedge_exit}
        tranche_pnl = _pnl(state, short_exit, hedge_exit)
        if tranche_pnl:
            state["realized_pnl_total"] = round(
                float(state.get("realized_pnl_total") or 0) + tranche_pnl["combined_pnl"], 2
            )
        state["status"] = (
            "closed" if state["short_open_quantity"] == 0 and state["hedge_open_quantity"] == 0
            else "partially_closed"
        )
        _save(state)
        return {
            "status": "success" if state["status"] == "closed" else "partial",
            "operation": "EXIT", "dry_run": False, "force_order": bool(args.force_order),
            "position_id": args.position_id, "short_exit": short_exit, "hedge_exit": hedge_exit,
            "remaining_quantity": state["open_quantity"],
            "short_open_quantity": state["short_open_quantity"],
            "hedge_open_quantity": state["hedge_open_quantity"],
            "realized_pnl_before_charges": tranche_pnl,
            "cumulative_realized_pnl_before_charges": state.get("realized_pnl_total"),
            "message": "Verify remaining quantities against the Upstox positions book.",
        }
    raise ValueError("Unsupported operation.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--operation", choices=["ENTRY", "EXIT"], required=True)
    parser.add_argument("--index")
    parser.add_argument("--expiry")
    parser.add_argument("--short-instrument-key")
    parser.add_argument("--hedge-instrument-key")
    parser.add_argument("--quantity", type=int)
    parser.add_argument("--position-id")
    parser.add_argument("--product", choices=["I", "D"], default="I")
    parser.add_argument("--order-type", choices=["MARKET", "LIMIT"], default="MARKET")
    parser.add_argument("--short-price", type=float, default=0)
    parser.add_argument("--hedge-price", type=float, default=0)
    parser.add_argument("--poll-seconds", type=int, default=8)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--allow-write", action="store_true")
    parser.add_argument("--force-order", action="store_true")
    args = parser.parse_args()
    try:
        if not 1 <= args.poll_seconds <= 60:
            raise ValueError("--poll-seconds must be between 1 and 60.")
        if args.order_type == "LIMIT" and (args.short_price <= 0 or args.hedge_price <= 0):
            raise ValueError("LIMIT orders require positive --short-price and --hedge-price.")
        result = run(args)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if result["status"] in {"preview", "success"} else 2
    except Exception as exc:
        attempted = bool(ACTION_STATE["order_submission_attempted"])
        print(json.dumps({
            "status": "error", "operation": args.operation,
            "dry_run": not args.execute, "force_order": args.force_order,
            "action_taken": bool(ACTION_STATE["order_accepted"]),
            "action_may_have_occurred": attempted,
            "error": _sdk_error(exc),
        }, indent=2, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
