"""External order-mutation routes.

Groups every ``/api/external/v1/orders/*`` endpoint under one module so the
routing surface for regular orders is easy to audit.

Two order-placement endpoints coexist:

* ``POST /orders/place``         — legacy route using ``services.orders_service``
                                   (raises on error; wrapped by ``handle_api_exception``)
* ``POST /orders/place-service`` — NEW route using ``sandbox_services.place_order_service``
                                   (returns structured ``{status, step, error}`` payload;
                                    wrapped by ``raise_from_service_result``)

Both place MARKET / LIMIT / SL / SL-M orders – the new one adds first-class
exception tagging plus opt-in offset support.
"""

from typing import Optional

from core.config import BUGDET_MIN,BUGDET_MAX
from fastapi import APIRouter, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from api.external_routes._common import (
    handle_api_exception,
    raise_from_service_result,
)
from api.external_routes.options import BudgetOptionOrdersRequest
from api.routes.orders import _raise_http, _service
from core.logger import get_logger
from models.order_models import ExitAllRequest, OrderIdsRequest, PartialExitRequest, PlaceOrderRequest
from sandbox_services.place_order_service import place_order as place_order_service
from sandbox_services.budget_option_order_service import (
    place_option_orders_by_budget,
)
from services.upstox_order_api import UpstoxOrderAPIError, get_order_book
from services.partial_exit_service import PartialExitError, execute_partial_exit

logger = get_logger(__file__)

router = APIRouter(
    prefix="/orders",
    tags=["external-orders"],
    responses={500: {"description": "Internal order service error"}},
)


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------
class PlaceOrderServiceRequest(BaseModel):
    """Request schema for the new ``place_order_service``-backed endpoint.

    Every field maps 1:1 to ``sandbox_services.place_order_service.place_order``.
    Extra fields are allowed so the router-level ``require_external_api_auth``
    dependency can read ``body.api_token`` from the same payload.
    """

    model_config = ConfigDict(extra="allow")

    instrument_token: str = Field(..., min_length=1, description="NSE_FO|64473 or URL-encoded form")
    order_type: Optional[str] = Field(
        default=None,
        description="MARKET | LIMIT | SL | SL-M. Auto-detected from sl/entry when omitted.",
    )
    transaction_type: str = Field(default="BUY", description="BUY or SELL")
    product: str = Field(default="D", description="'D' delivery (default) or 'I' intraday")
    lot: int = Field(default=1, ge=1, description="Number of lots (default 1)")
    entry: Optional[float] = Field(
        default=None,
        description="Limit price, or offset from LTP when is_offset=True. Omit for market.",
    )
    sl: Optional[float] = Field(
        default=None,
        description="Stop-loss trigger, or offset from LTP when is_offset=True. Promotes order to SL / SL-M.",
    )
    sl_market: bool = Field(default=False, description="If sl is set, use SL-M instead of SL.")
    sl_limit: Optional[float] = Field(default=None, description="Explicit SL limit price.")
    symbol: Optional[str] = Field(default=None, description="NIFTY / SENSEX / ... for lot-size lookup.")
    is_offset: bool = Field(default=False, description="Treat entry/sl as offsets from live LTP.")
    lot_size_override: Optional[int] = Field(default=None, ge=1, description="Bypass the lot-size map.")
    validity: str = Field(default="DAY", description="DAY or IOC.")
    is_amo: bool = Field(default=False, description="After-market order.")
    tag: Optional[str] = Field(default=None, max_length=40, description="Upstox order tag (max 40 chars).")
    disclosed_quantity: int = Field(default=0, ge=0)
    slice_order: bool = Field(default=True, description="Enable Upstox order slicing (v3 default).")
    algo_name: Optional[str] = Field(default=None, description="Optional algo identifier forwarded to the broker.")


# ---------------------------------------------------------------------------
# Budget defaults (used when the caller omits a field or sends null)
# ---------------------------------------------------------------------------
_BUDGET_DEFAULTS: dict = {
    "underlying_key": "NSE_INDEX|Nifty 50",
    "budget_min": BUGDET_MIN,
    "budget_max": BUGDET_MAX,
    "execute": True,
}


# ---------------------------------------------------------------------------
# Budget-response helpers (verbose=False -> pick lowest-priced match only)
# ---------------------------------------------------------------------------

# IMPORTANT: ``matching_contracts`` MUST come first — it is the actual key
# emitted by ``place_option_orders_by_budget`` (see PREVIEW payload).
_MATCH_LIST_KEYS = (
    "matching_contracts",
    "matches",
    "contracts",
    "orders",
    "results",
    "preview",
    "items",
)

_PRICE_KEYS = ("ltp", "premium", "entry", "price", "last_price", "lastPrice")

_TRUE_STRINGS = {"1", "true", "yes", "on", "y", "t"}


def _as_bool(value, default: bool = False) -> bool:
    """Parse booleans defensively so ``"false"`` doesn't become ``True``."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in _TRUE_STRINGS
    return bool(value)


def _extract_match_list(result: dict) -> tuple[Optional[str], Optional[list]]:
    """Return ``(key, list)`` for the first non-empty match list in ``result``."""
    if not isinstance(result, dict):
        return None, None
    for key in _MATCH_LIST_KEYS:
        value = result.get(key)
        if isinstance(value, list) and value:
            return key, value
    return None, None


def _contract_price(item) -> float:
    """Best-effort numeric price for a single contract payload.

    Falls back to ``+inf`` so unknown shapes never win the "lowest" pick.
    """
    if not isinstance(item, dict):
        return float("inf")
    for key in _PRICE_KEYS:
        value = item.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    return float("inf")


def _compact_to_lowest_match(result: dict) -> dict:
    """Collapse a verbose budget-order result to the single lowest-priced match.

    Anything we can't safely identify as a match list (e.g. ``NO_MATCHES``)
    is returned untouched so the caller still sees ``status`` / ``note``.
    """
    _key, matches = _extract_match_list(result)
    if not matches:
        return result

    lowest = min(matches, key=_contract_price)
    compact: dict = {
        "status": result.get("status"),
        "matching_contracts_count": result.get("matching_contracts_count", len(matches)),
        "match": lowest,
    }
    if "note" in result:
        compact["note"] = result["note"]

    # Keep execution evidence in the default compact response. In particular,
    # frontend callers must not lose broker order IDs or fetched order details.
    for key in (
        "mode",
        "execution_settings",
        "selected_contracts_count",
        "selected_instrument_key",
        "placement_results",
        "successful_orders",
        "failed_orders",
    ):
        if key in result:
            compact[key] = result[key]
    return compact


# ---------------------------------------------------------------------------
# Legacy route (services.orders_service) — kept for URL compatibility
# ---------------------------------------------------------------------------
@router.post("/place")
def external_place_order(body: PlaceOrderRequest):
    """Legacy single-order placement.

    Kept exactly as before – delegates to ``services.orders_service`` and
    surfaces its ``ApiException`` via ``_raise_http``.
    """
    try:
        return _service.place_order(body)
    except Exception as exc:
        _raise_http(exc, action="order")


# ---------------------------------------------------------------------------
# NEW route (sandbox_services.place_order_service)
# ---------------------------------------------------------------------------
@router.post("/place-service")
def external_place_order_service(body: dict):
    """Place one direct order or run the budget-filtered option workflow.

    Budget requests are recognized by the presence of any budget-selection
    field (budget_min, budget_max, option_type). Direct single-order requests
    continue to require instrument_token exactly as before.

    Budget defaults (applied when the field is omitted or ``null``):

    * ``underlying_key`` → ``"NSE_INDEX|Nifty 50"``
    * ``budget_min``     → ``60``
    * ``budget_max``     → ``70``
    * ``execute``        → ``true``

    Budget responses honour a ``verbose`` flag (default ``False``):

    * ``verbose=False`` → compact payload with only the **lowest-priced
      matching contract** (``{"status", "matching_contracts_count",
      "match", "note"}``).
    * ``verbose=True``  → full, unchanged service payload.
    """
    is_budget_request = any(
        key in body for key in ("budget_min", "budget_max", "option_type")
    )
    # Read once from the raw body so it works regardless of whether the
    # BudgetOptionOrdersRequest model declares / permits the field.
    verbose = _as_bool(body.get("verbose"), default=False)

    try:
        if is_budget_request:
            # Fill in missing budget defaults; explicit non-None values win.
            budget_payload = dict(body)
            for key, default in _BUDGET_DEFAULTS.items():
                if budget_payload.get(key) is None:
                    budget_payload[key] = default

            try:
                budget_body = BudgetOptionOrdersRequest.model_validate(budget_payload)
            except ValidationError as exc:
                errors = []
                for item in exc.errors():
                    detail = dict(item)
                    detail["loc"] = ("body", *detail.get("loc", ()))
                    errors.append(detail)
                raise RequestValidationError(errors, body=budget_payload) from exc

            result = place_option_orders_by_budget(
                underlying_key=budget_body.underlying_key,
                budget_min=budget_body.budget_min,
                budget_max=budget_body.budget_max,
                option_type=budget_body.option_type,
                expiry=budget_body.expiry,
                offset_override=budget_body.offset_override,
                execute=budget_body.execute,
                max_orders=budget_body.max_orders,
                lot=budget_body.lot,
                transaction_type=budget_body.transaction_type,
                product=budget_body.product,
                order_type=budget_body.order_type,
                validity=budget_body.validity,
                is_amo=budget_body.is_amo,
                tag=budget_body.tag,
                slice_order=budget_body.slice_order,
                strict_lot_size=budget_body.strict_lot_size,
            )
            raise_from_service_result(
                result,
                action="budget-option-orders",
                accepted_statuses=("PREVIEW", "NO_MATCHES"),
            )

            # NEW: default response is compact (single lowest-priced match).
            # Verbose callers receive the full, unchanged service payload.
            if not verbose:
                result = _compact_to_lowest_match(result)

            if isinstance(result, dict) and result.get("status") == "PARTIAL_SUCCESS":
                return JSONResponse(status_code=207, content=result)
            return result

        try:
            direct_body = PlaceOrderServiceRequest.model_validate(body)
        except ValidationError as exc:
            errors = []
            for item in exc.errors():
                detail = dict(item)
                detail["loc"] = ("body", *detail.get("loc", ()))
                errors.append(detail)
            raise RequestValidationError(errors, body=body) from exc

        result = place_order_service(
            instrument_token=direct_body.instrument_token,
            order_type=direct_body.order_type,
            transaction_type=direct_body.transaction_type,
            product=direct_body.product,
            lot=direct_body.lot,
            entry=direct_body.entry,
            sl=direct_body.sl,
            sl_market=direct_body.sl_market,
            sl_limit=direct_body.sl_limit,
            symbol=direct_body.symbol,
            is_offset=direct_body.is_offset,
            lot_size_override=direct_body.lot_size_override,
            validity=direct_body.validity,
            is_amo=direct_body.is_amo,
            tag=direct_body.tag,
            disclosed_quantity=direct_body.disclosed_quantity,
            slice_order=direct_body.slice_order,
            algo_name=direct_body.algo_name,
        )

        raise_from_service_result(result, action="place-order")
        if isinstance(result, dict):
            # Copy so we don't mutate whatever the service handed back
            # (callers / caches may hold a reference to the same dict).
            return {**result, "verbose": verbose}
        return result

    except (HTTPException, RequestValidationError):
        raise
    except Exception:
        logger.exception("Unexpected external place-service request failure")
        raise HTTPException(
            status_code=500,
            detail={"error": "Unexpected external place-service error."},
        ) from None


# ---------------------------------------------------------------------------
# Cancel / exit / bulk / single routes (unchanged behaviour)
# ---------------------------------------------------------------------------
@router.post("/cancel/bulk")
def external_cancel_orders(body: OrderIdsRequest):
    try:
        return {"results": _service.cancel_orders(body.order_ids)}
    except Exception as exc:
        _raise_http(exc, action="cancel")


@router.post("/partial-exit")
def external_partial_exit_by_order_id(body: PartialExitRequest):
    """Exit a requested number of lots using the original Upstox order ID only."""
    try:
        return execute_partial_exit(body)
    except PartialExitError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"error": str(exc)}) from exc
    except Exception as exc:
        logger.exception("External lot-based partial exit failed")
        raise HTTPException(status_code=502, detail={"error": "Partial exit failed safely; check broker and execution records before retrying."}) from exc


@router.post("/exit-by-ids")
def external_exit_orders(body: OrderIdsRequest):
    try:
        return {"results": _service.exit_orders(body.order_ids)}
    except Exception as exc:
        _raise_http(exc, action="exit")


@router.post("/exit-all")
def external_exit_all(body: ExitAllRequest = ExitAllRequest()):
    try:
        result = _service.exit_all_positions(tag=body.tag, segment=body.segment)
        if result.get("status") == "exit_all_partial_success":
            return JSONResponse(status_code=207, content=result)
        return result
    except Exception as exc:
        _raise_http(exc, action="exit")


@router.post("/{order_id}/cancel")
def external_cancel_single_order(order_id: str):
    try:
        return _service.cancel_order(order_id)
    except Exception as exc:
        _raise_http(exc, action="cancel")


@router.post("/{order_id}/exit")
def external_exit_single_order(order_id: str):
    try:
        return _service.exit_order(order_id)
    except Exception as exc:
        _raise_http(exc, action="exit")


# ---------------------------------------------------------------------------
# Order book
# ---------------------------------------------------------------------------
@router.post("/order-book")
def external_broker_order_book(body: dict):
    """Fetch current-day Upstox orders; router dependency validates body.api_token."""
    try:
        return get_order_book()
    except UpstoxOrderAPIError as exc:
        detail = {"error": str(exc)}
        if exc.payload:
            detail["broker_error"] = exc.payload
        raise HTTPException(status_code=exc.status_code, detail=detail) from None
    except Exception:
        logger.exception("Could not retrieve the external Upstox broker order book")
        raise HTTPException(
            status_code=503,
            detail={"error": "The Upstox broker order book is temporarily unavailable."},
        ) from None