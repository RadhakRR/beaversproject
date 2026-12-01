"""Typed synthetic procurement evidence, approval gates and explicit action contracts."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from beavers_choice.domain.models.inventory import PositiveQuantity, Quantity, StockEvidence
from beavers_choice.domain.models.records import utc_now

Cost = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=4, allow_inf_nan=False)]
Money = Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=2, allow_inf_nan=False)]
Currency = Literal["CAD", "USD"]


class SourceRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class SupplierRecord(SourceRecord):
    supplier_id: str = Field(min_length=1, max_length=128)
    supplier_name: str = Field(min_length=1)
    country: str = Field(min_length=1)
    region: str = Field(min_length=1)
    purchase_currency: Currency
    typical_lead_days: int = Field(ge=0, le=365)
    on_time_delivery_pct: Decimal = Field(ge=0, le=100, allow_inf_nan=False)
    certification: str
    status: str = Field(min_length=1)


class SupplierOffer(SourceRecord):
    source_id: str = Field(min_length=1, max_length=128)
    sku: str = Field(min_length=1, max_length=128)
    supplier_id: str = Field(min_length=1, max_length=128)
    priority_rank: int = Field(ge=1)
    quoted_unit_cost: Cost
    quoted_currency: Currency
    minimum_order_qty: PositiveQuantity
    lead_days: int = Field(ge=0, le=365)
    status: str = Field(min_length=1)
    capacity_qty: Quantity | None = None  # Absent in supplied CSV; never fabricated.


class ReorderRule(SourceRecord):
    rule_id: str = Field(min_length=1, max_length=128)
    warehouse_id: str = Field(min_length=1, max_length=128)
    sku: str = Field(min_length=1, max_length=128)
    target_cover_days: int = Field(ge=1, le=3650)
    avg_daily_demand_qty: Quantity
    preferred_supplier_id: str = Field(min_length=1, max_length=128)
    max_auto_po_cad: Money


class ProcurementPolicy(SourceRecord):
    policy_id: Literal["POL-003"] = "POL-003"
    cap_cad: Money


class FXRate(SourceRecord):
    rate_date: date
    from_currency: Currency
    to_currency: Currency
    rate: Decimal = Field(gt=0, max_digits=20, decimal_places=14, allow_inf_nan=False)
    note: str


class ReorderEvaluation(SourceRecord):
    stock: StockEvidence
    rule: ReorderRule
    eligible_supply: Quantity
    target_quantity: Quantity
    demand_shortfall: Quantity
    reorder_triggered: bool
    proposed_need: Quantity
    reason: str


class OfferComparison(SourceRecord):
    offer: SupplierOffer
    supplier: SupplierRecord
    order_quantity: PositiveQuantity
    subtotal: Money
    comparison_total_cad: Money | None = None
    fx_date: date | None = None
    fx_rate: Decimal | None = None
    eligible: bool
    exclusion_reasons: tuple[str, ...] = ()
    capacity_unknown: bool
    cross_border_review_required: bool


class ProcurementAssessment(SourceRecord):
    assessment_id: str
    inquiry_id: str | None = None
    po_id: str | None = None
    status: Literal["APPROVAL_REQUIRED", "NO_REORDER_NEEDED", "NO_QUALIFIED_SUPPLIER", "INSUFFICIENT_CAPACITY", "CLARIFICATION_REQUIRED", "NOT_READY", "EXISTING_ORDER", "REPLENISHMENT_IN_PROGRESS"]
    evaluation: ReorderEvaluation | None = None
    offers: tuple[OfferComparison, ...] = ()
    selected_source_id: str | None = None
    proposed_quantity: PositiveQuantity | None = None
    policy_cap_cad: Money | None = None
    exceeds_reference_cap: bool = False
    approval_required: bool = False
    source_hashes: dict[str, str] = Field(default_factory=dict)
    assessed_at: datetime = Field(default_factory=utc_now)
    simulation_only: Literal[True] = True
    inventory_changed: Literal[False] = False
    assistant_message: str


POStatus = Literal["PENDING_APPROVAL", "APPROVED", "REJECTED", "RECEIVED"]


class POEvent(SourceRecord):
    event_id: int
    event_type: str
    previous_status: POStatus | None
    new_status: POStatus
    actor: str
    request_id: str
    details: dict = Field(default_factory=dict)
    created_at: datetime


class PurchaseOrderView(SourceRecord):
    po_id: str
    status: POStatus
    version: int
    proposal: ProcurementAssessment
    current_stock_version: int | None
    events: tuple[POEvent, ...] = ()
    simulation_only: Literal[True] = True


class ApprovalCommand(SourceRecord):
    request_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=1, strict=True)
    decision: Literal["APPROVE", "REJECT"]
    confirmation: Literal[True]

    @field_validator("confirmation", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError("Explicit confirmation is required")
        return value


class ReceiveCommand(SourceRecord):
    request_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=1, strict=True)
    expected_stock_version: int = Field(ge=1, strict=True)
    confirmation: Literal[True]

    _confirmation = field_validator("confirmation", mode="before")(ApprovalCommand.explicit_confirmation.__func__)


class ProcurementActionResult(SourceRecord):
    order: PurchaseOrderView
    request_replayed: bool = False
    tool_name: str | None = None


class ProcurementHistoryItem(SourceRecord):
    assessment: ProcurementAssessment
    workflow_id: str | None


class ProcurementError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class ReplenishmentEstimate(SourceRecord):
    source_id: str
    lead_days: int = Field(ge=0, le=365)
    approval_required: bool
    capacity_unknown: bool
    source_hashes: dict[str, str]
