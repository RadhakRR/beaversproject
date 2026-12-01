"""Source-grounded, nonbinding delivery planning contracts."""
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from beavers_choice.domain.models.inventory import PositiveQuantity, Quantity, StockEvidence
from beavers_choice.domain.models.procurement import Money
from beavers_choice.domain.models.records import utc_now


class LogisticsRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


class DeliveryLane(LogisticsRecord):
    lane_id: str = Field(min_length=1, max_length=128)
    origin_warehouse_id: str = Field(min_length=1, max_length=128)
    destination_country: Literal["Canada", "USA"]
    destination_region: str = Field(min_length=2, max_length=3, pattern=r"^[A-Z]+$")
    min_transit_days: int = Field(ge=0, le=365)
    max_transit_days: int = Field(ge=0, le=365)
    base_freight_cad: Money
    currency: Literal["CAD"]
    requires_customs: bool
    active: bool = True

    @field_validator("base_freight_cad")
    @classmethod
    def cents(cls, value):
        return value.quantize(Decimal("0.01"))

    @model_validator(mode="after")
    def ordered_days(self):
        if self.max_transit_days < self.min_transit_days:
            raise ValueError("Transit range must be ordered")
        return self


class ShipmentLeg(LogisticsRecord):
    lane: DeliveryLane
    quantity: PositiveQuantity
    available_now: Quantity
    handling_days: int = Field(ge=0, le=365)
    replenishment_delay_days: int = Field(ge=0, le=365)
    replenishment_source: str | None = None
    replenishment_approval_required: bool = False
    replenishment_capacity_unknown: bool = False
    earliest_arrival: date
    latest_arrival: date
    provisional: bool


class DeliveryOption(LogisticsRecord):
    option_id: str
    kind: Literal["SINGLE", "SPLIT", "CONDITIONAL_BACKORDER", "PARTIAL"]
    legs: tuple[ShipmentLeg, ...]
    covered_quantity: Quantity
    shortfall: Quantity
    estimated_base_freight_cad: Money
    earliest_complete_arrival: date | None
    latest_complete_arrival: date | None
    meets_requested_date: bool | None = None
    provisional: bool
    constraints: tuple[str, ...] = ()


class LogisticsAssessment(LogisticsRecord):
    assessment_id: str
    inquiry_id: str | None = None
    status: Literal["ESTIMATED", "PROVISIONAL", "NO_FEASIBLE_OPTION", "NO_LANE", "CLARIFICATION_REQUIRED", "NOT_READY"]
    sku: str | None = None
    quantity: PositiveQuantity | None = None
    unit_of_measure: str | None = None
    destination_country: str | None = None
    destination_region: str | None = None
    planning_date: date | None = None
    requested_delivery_date: date | None = None
    stock_evidence: tuple[StockEvidence, ...] = ()
    missing_warehouse_ids: tuple[str, ...] = ()
    options: tuple[DeliveryOption, ...] = ()
    source_hashes: dict[str, str] = Field(default_factory=dict)
    assumptions: tuple[str, ...] = ()
    assessed_at: datetime = Field(default_factory=utc_now)
    simulation_only: Literal[True] = True
    inventory_changed: Literal[False] = False
    shipment_booked: Literal[False] = False
    assistant_message: str


class LogisticsHistoryItem(LogisticsRecord):
    assessment: LogisticsAssessment
    workflow_id: str | None


class LogisticsError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)
