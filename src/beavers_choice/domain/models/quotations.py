"""Multi-item request/stock/quote contracts, separate from the legacy SKU models."""

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator

from beavers_choice.domain.models.helper_operations import HelperError, HelperInput


class QuotationError(HelperError):
    """Preserve typed domain errors through the shared helper transaction scope."""


class SalesRequest(HelperInput):
    run_id: str = Field(strict=True, min_length=1, max_length=128)
    request_id: str = Field(strict=True, min_length=1, max_length=128)
    source_row: int = Field(strict=True, ge=1, le=20)
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    text: str = Field(strict=True, min_length=1, max_length=16000)
    request_date: date
    need_by: date | None = None
    fulfillment_policy: Literal["ALL_OR_NOTHING", "EXPLICIT_PARTIAL"] = "ALL_OR_NOTHING"
    requested_discount_rate: Decimal | None = Field(default=None, ge=0, lt=1, decimal_places=4, allow_inf_nan=False)

    @field_validator("requested_discount_rate", mode="before")
    @classmethod
    def strict_discount(cls, value):
        if value is not None and not isinstance(value, (str, Decimal)):
            raise ValueError("Discount rates must be decimal strings")
        return value

    @field_validator("request_date", "need_by", mode="before")
    @classmethod
    def strict_date(cls, value):
        if value is None:
            return value
        if isinstance(value, datetime) or not isinstance(value, (str, date)):
            raise ValueError("Business dates must be ISO dates")
        if isinstance(value, str) and (len(value) != 10 or "T" in value):
            raise ValueError("Business dates must be ISO dates")
        return value


class RequestLine(HelperInput):
    line_id: str
    raw_description: str
    raw_unit: str
    requested_quantity: int | None = Field(default=None, strict=True, gt=0, le=10**9)
    catalog_item: str | None = None
    quantity_in_units: int | None = Field(default=None, strict=True, gt=0, le=10**9)
    resolution: Literal["RESOLVED", "NEEDS_CLARIFICATION", "UNSUPPORTED"]
    attributes: dict[str, str] = Field(default_factory=dict)
    evidence: str


class InventoryDecision(HelperInput):
    line_id: str
    catalog_item: str | None
    stock_as_of: int | None = Field(ge=0, strict=True)
    held_units: int = Field(default=0, ge=0, strict=True)
    spendable_stock: int | None = Field(ge=0, strict=True)
    shortage: int | None = Field(ge=0, strict=True)
    supplier_eta: date | None
    outcome: Literal["AVAILABLE", "REPLENISHMENT_REQUIRED", "NEEDS_CLARIFICATION", "DECLINED"]
    reason: str


class InventoryPlan(HelperInput):
    request_id: str
    lines: tuple[RequestLine, ...] = Field(min_length=1, max_length=50)
    ledger_version: int = Field(ge=0, strict=True)
    ledger_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    assessed_as_of: str
    need_by: date | None
    decisions: tuple[InventoryDecision, ...]
    purchase_cost: Decimal = Field(ge=0, decimal_places=2, allow_inf_nan=False)
    reasons: tuple[str, ...] = ()


class QuotationLine(HelperInput):
    line_id: str
    catalog_item: str | None
    quantity: int | None = Field(gt=0, strict=True)
    unit_price: Decimal | None = Field(ge=0, decimal_places=4, allow_inf_nan=False)
    discount_rate: Decimal | None = Field(ge=0, lt=1, decimal_places=4, allow_inf_nan=False)
    line_total: Decimal | None = Field(ge=0, decimal_places=2, allow_inf_nan=False)
    status: Literal["QUOTABLE", "NEEDS_CLARIFICATION", "UNSUPPORTED", "DECLINED"]
    reason: str


class Quote(HelperInput):
    quote_id: str
    request_id: str
    revision: int = Field(ge=1, strict=True)
    ledger_version: int = Field(ge=0, strict=True)
    ledger_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    valid_until: date
    lines: tuple[QuotationLine, ...] = Field(min_length=1, max_length=50)
    total: Decimal = Field(ge=0, decimal_places=2, allow_inf_nan=False)
    currency: Literal["SIMULATED_DOLLAR"] = "SIMULATED_DOLLAR"
    assumptions: tuple[str, ...]
    quote_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    policy_version: Literal["PRICING-V1-PROPOSED"] = "PRICING-V1-PROPOSED"
    status: Literal["QUOTED", "AWAITING_APPROVAL", "NEEDS_CLARIFICATION", "DECLINED"]
    complete_order_quote: bool
    approval_reasons: tuple[str, ...]
    historical_context: tuple[dict, ...] = ()  # Internal only, never in customer text.


class QuotationAssessment(HelperInput):
    request: SalesRequest
    inventory: InventoryPlan
    quote: Quote
    customer_message: str
    request_replayed: bool = False
    evidence_current: bool = True
