"""Request models for the standalone index market-data API."""
from __future__ import annotations
from pydantic import BaseModel, ConfigDict, Field

class IndexSignalRequest(BaseModel):
    """Index selector shared by the internal and external index endpoints."""
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "underlying_key": "NSE_INDEX|Nifty 50",
                "expiry": None,
            }
        },
    )
    underlying_key: str = Field(
        default="NSE_INDEX|Nifty 50",
        min_length=1,
        description="Index key or alias: NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX or BANKEX.",
    )
    expiry: str | None = Field(default=None, description=(
            "Optional expiry override (YYYY-MM-DD). Omit or set null to let the "
            "option-contract service discover the nearest available non-expired expiry."
        ))
