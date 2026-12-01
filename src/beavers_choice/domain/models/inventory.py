"""Typed synthetic stock, snapshot evidence, and read-only assessment contracts."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from beavers_choice.domain.models.catalog import CatalogProduct
from beavers_choice.domain.models.records import Record, utc_now

Quantity = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=3, allow_inf_nan=False)]
PositiveQuantity = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=3, allow_inf_nan=False)]


class WarehouseRecord(Record):
    warehouse_id: str = Field(min_length=1, max_length=128)
    warehouse_name: str = Field(min_length=1)
    city: str = Field(min_length=1)
    province: str = Field(min_length=1)
    country: str = Field(min_length=1)
    handling_days: int = Field(ge=0, le=365)
    active: bool = True


class StockRecord(Record):
    inventory_id: str = Field(min_length=1, max_length=128)
    warehouse_id: str = Field(min_length=1, max_length=128)
    sku: str = Field(min_length=1, max_length=128)
    unit_of_measure: str = Field(min_length=1, max_length=20)
    on_hand_qty: Quantity
    reserved_qty: Quantity
    inbound_qty: Quantity
    safety_stock_qty: Quantity
    reorder_point_qty: Quantity
    snapshot_date: date
    on_hold: bool = False
    version: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def consistent_balance(self):
        if self.reserved_qty > self.on_hand_qty:
            raise ValueError("Reserved quantity cannot exceed on-hand stock")
        return self


class StockUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, strict=True)
    on_hand_qty: Quantity
    reserved_qty: Quantity
    on_hold: bool = False

    @model_validator(mode="after")
    def consistent_balance(self):
        if self.reserved_qty > self.on_hand_qty:
            raise ValueError("Reserved quantity cannot exceed on-hand stock")
        return self


class StockEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    inventory_id: str
    sku: str
    warehouse_id: str
    warehouse_name: str
    city: str
    unit_of_measure: str
    on_hand_qty: Quantity
    reserved_qty: Quantity
    atp_qty: Quantity
    inbound_qty: Quantity
    safety_stock_qty: Quantity
    snapshot_date: date
    version: int
    stock_updated_at: datetime
    on_hold: bool
    warehouse_active: bool


class Allocation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    warehouse_id: str
    quantity: PositiveQuantity


class InventoryAssessment(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    check_id: str
    inquiry_id: str | None = None
    sku: str | None = None
    requested_quantity: PositiveQuantity | None = None
    unit_of_measure: str | None = None
    warehouse_id: str | None = None
    status: Literal["AVAILABLE", "PARTIAL", "OUT_OF_STOCK", "AVAILABILITY_ONLY", "UNKNOWN_STOCK", "CLARIFICATION_REQUIRED", "UOM_MISMATCH", "PRODUCT_NOT_FOUND", "WAREHOUSE_NOT_FOUND", "INVENTORY_NOT_READY"]
    missing_fields: tuple[str, ...] = ()
    candidate_products: tuple[CatalogProduct, ...] = ()
    total_atp: Quantity | None = None
    shortfall: Quantity | None = None
    single_warehouse_options: tuple[str, ...] = ()
    suggested_split: tuple[Allocation, ...] = ()
    evidence: tuple[StockEvidence, ...] = ()
    missing_warehouse_ids: tuple[str, ...] = ()
    assessed_at: datetime = Field(default_factory=utc_now)
    source_name: str = "Supplied synthetic Warehouses.csv and Inventory.csv; unit from operational product catalog"
    simulation_only: Literal[True] = True
    reservation_created: Literal[False] = False
    assistant_message: str


class InventoryCheckRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    check_id: str
    customer_id: str
    session_id: str
    request_id: str
    workflow_id: str | None = None
    assessment: InventoryAssessment
    created_at: datetime


class InventoryError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)
