"""Validated request models for order APIs."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field, model_validator

from core.config import (
    DEFAULT_ORDER_QUANTITY, DEFAULT_PRODUCT, DEFAULT_ORDER_TYPE, DEFAULT_VALIDITY,
)


class PlaceOrderRequest(BaseModel):
    instrument_token: str = Field(min_length=3, max_length=100)
    trading_symbol: str | None = Field(default=None, max_length=100)
    segment: str | None = Field(default=None, max_length=30)
    quantity: int = Field(default=DEFAULT_ORDER_QUANTITY, gt=0, description="Absolute units. Use this OR lot, not both.")
    lot: int | None = Field(default=None, ge=1, description="Number of lots. When supplied, quantity is calculated from the instrument lot size.")
    symbol: str | None = Field(default=None, max_length=30, description="Underlying symbol for lot-size fallback: NIFTY, BANKNIFTY or SENSEX.")
    lot_size_override: int | None = Field(default=None, ge=1, description="Optional explicit lot size override for lot-based placement.")
    # This service's browser workflow is BUY-only; SELL is reserved for exit logic.
    transaction_type: Literal["BUY"] = "BUY"
    product: Literal["I", "D", "MTF"] = DEFAULT_PRODUCT
    order_type: Literal["MARKET", "LIMIT", "SL", "SL-M"] = DEFAULT_ORDER_TYPE
    validity: Literal["DAY", "IOC"] = DEFAULT_VALIDITY
    price: float = Field(default=0, ge=0)
    trigger_price: float = Field(default=0, ge=0)
    disclosed_quantity: int = Field(default=0, ge=0)
    is_amo: bool = False
    slice: bool = False
    tag: str | None = Field(default=None, max_length=40)
    verbose: bool = Field(default=False, description="Return the full legacy placement response when true; otherwise return a compact execution summary.")

    @model_validator(mode="after")
    def validate_order_prices(self):
        if self.lot is not None and "quantity" in self.model_fields_set:
            raise ValueError("Provide either lot or quantity, not both.")
        if self.order_type == "MARKET" and self.price != 0:
            raise ValueError("MARKET orders must use price=0")
        if self.order_type in {"SL", "SL-M"} and self.trigger_price <= 0:
            raise ValueError("SL and SL-M orders require trigger_price > 0")
        if self.order_type == "LIMIT" and self.price <= 0:
            raise ValueError("LIMIT orders require price > 0")
        return self


class OrderIdsRequest(BaseModel):
    order_ids: list[str] = Field(min_length=1, max_length=50)


class PartialExitRequest(BaseModel):
    """Request a partial exit by original Upstox order ID and number of lots."""
    order_id: str = Field(min_length=1, max_length=100)
    lots_to_exit: int = Field(ge=1, le=1000)


class ExitAllRequest(BaseModel):
    tag: str | None = Field(default=None, max_length=40)
    segment: str | None = Field(default=None, max_length=20)
