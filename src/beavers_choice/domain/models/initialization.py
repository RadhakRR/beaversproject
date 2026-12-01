"""Typed evidence for isolated starter initialization; no agent business contracts."""

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class InitializationError(Exception):
    """Safe operational code; raw subprocess output is never customer output."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class SourceFingerprint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    filename: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    bytes: int = Field(ge=1)
    rows: int | None = Field(default=None, ge=1)


class InitializationReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["CREATED", "REOPENED"]
    schema_version: Literal[1] = 1
    seed: int = Field(ge=0, le=2**32 - 1)
    store_id: str
    initialized_at: str
    initial_date: Literal["2025-01-01"] = "2025-01-01"
    initial_funding: Decimal
    initial_inventory_value: Decimal
    initial_cash_balance: Decimal
    catalog_items: int
    stocked_items: int
    historical_requests: int
    historical_quotes: int
    historical_unpriced_quotes: int = Field(ge=0)
    evaluation_requests: int
    sources: tuple[SourceFingerprint, ...]
    integrity: Literal["ok"] = "ok"
    foreign_key_violations: Literal[0] = 0
    # Current counts can grow later; initial balances above remain immutable.
    table_rows: dict[str, int]
    warnings: tuple[str, ...] = ()
