"""Strict low-level helper contracts; quotation/fulfillment workflows remain separate."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class HelperError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class HelperInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class InventoryReadRequest(HelperInput):
    as_of_date: str = Field(strict=True, min_length=10, max_length=40)


class StockReadRequest(InventoryReadRequest):
    item_name: str = Field(strict=True, min_length=1, max_length=100)


class DeliveryReadRequest(HelperInput):
    input_date: str = Field(strict=True, min_length=10, max_length=40)
    quantity: int = Field(strict=True, gt=0, le=10**9)


class HistoryReadRequest(HelperInput):
    search_terms: list[str] = Field(min_length=1, max_length=8)
    limit: int = Field(default=5, strict=True, ge=1, le=20)

    @field_validator("search_terms", mode="before")
    @classmethod
    def terms(cls, value):
        if not isinstance(value, list) or any(not isinstance(x, str) or not x.strip() or len(x) > 80 for x in value):
            raise ValueError("Invalid bounded search terms")
        return value


class HelperTransactionLine(HelperInput):
    item_name: str = Field(strict=True, min_length=1, max_length=100)
    transaction_type: Literal["stock_orders", "sales"]
    quantity: int = Field(strict=True, gt=0, le=10**9)
    price: Decimal = Field(gt=0, max_digits=14, decimal_places=2, allow_inf_nan=False)

    @field_validator("price", mode="before")
    @classmethod
    def exact_money(cls, value):
        if not isinstance(value, (str, Decimal)):
            raise ValueError("Money must be a decimal string")
        return value


class HelperBatchRequest(HelperInput):
    action_id: str = Field(strict=True, min_length=1, max_length=128)
    effective_date: str = Field(strict=True, min_length=10, max_length=40)
    lines: tuple[HelperTransactionLine, ...] = Field(min_length=1, max_length=50)


@dataclass(frozen=True)
class ConfirmedHelperAction:
    """Application-supplied capability, never accepted as an LLM tool argument."""

    batch: HelperBatchRequest
    actor: str
    roles: tuple[str, ...]
    confirmation: bool


class HelperObservation(HelperInput):
    operation: str
    data: dict
    simulation_only: Literal[True] = True


class HelperCallRecord(HelperInput):
    helper: str
    success: bool
    error_code: str | None = None
