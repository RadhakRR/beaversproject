"""Synthetic customer acceptance, atomic reservations and reversible sales contracts."""
from datetime import datetime
from decimal import Decimal
from typing import Literal
from pydantic import Field, field_validator
from beavers_choice.domain.models.procurement import SourceRecord, Money, ApprovalCommand
from beavers_choice.domain.models.pricing import QuoteProposal
from beavers_choice.domain.models.inventory import PositiveQuantity
from beavers_choice.domain.models.records import utc_now


class SalesProfile(SourceRecord):
    customer_id: str = Field(min_length=1, max_length=128)
    currency: Literal["CAD", "USD"]
    payment_terms: str = Field(min_length=1)
    credit_limit_local: Money


class SalesPolicy(SourceRecord):
    credit_hold_blocks: Literal[True] = True
    tentative_reservation_ttl_minutes: int = Field(ge=1, le=1440)


class OrderAcceptance(SourceRecord):
    request_id: str = Field(min_length=1, max_length=128)
    quote_id: str = Field(min_length=1, max_length=128)
    quote_revision: int = Field(ge=1, strict=True)
    expected_quote_version: int = Field(ge=1, strict=True)
    customer_accepted: Literal[True]
    credit_result: Literal["PASS", "HOLD"]
    payment_result: Literal["SUCCESS", "FAILED"]

    _accepted = field_validator("customer_accepted", mode="before")(ApprovalCommand.explicit_confirmation.__func__)


class CancelOrder(SourceRecord):
    request_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=1, strict=True)
    confirmation: Literal[True]
    _confirmed = field_validator("confirmation", mode="before")(ApprovalCommand.explicit_confirmation.__func__)


class OrderStatusInput(SourceRecord):
    order_id: str = Field(min_length=1, max_length=128)


class ReservationPlan(SourceRecord):
    reservation_id: str
    inventory_id: str
    warehouse_id: str
    sku: str
    unit_of_measure: str
    quantity: PositiveQuantity
    expected_stock_version: int = Field(ge=1)


class OrderProposal(SourceRecord):
    order_id: str
    quote_id: str
    quote_revision: int
    expected_quote_version: int
    accepted_quote: QuoteProposal
    allocations: tuple[ReservationPlan, ...]
    credit_currency: Literal["CAD", "USD"]
    credit_amount: Money
    credit_limit: Money
    existing_credit_exposure: Money
    credit_fx_date: str | None = None
    credit_fx_rate: Decimal
    payment_terms: str
    customer_accepted: Literal[True] = True
    credit_result: Literal["PASS"] = "PASS"
    payment_result: Literal["SUCCESS"] = "SUCCESS"
    sales_source_hash: str
    created_at: datetime = Field(default_factory=utc_now)
    simulation_only: Literal[True] = True


class ReservationView(SourceRecord):
    reservation_id: str
    inventory_id: str
    warehouse_id: str
    sku: str
    quantity: PositiveQuantity
    status: Literal["ACTIVE", "RELEASED"]
    reserved_stock_version: int
    released_stock_version: int | None = None


class SalesEvent(SourceRecord):
    event_id: int
    event_type: str
    actor: str
    request_id: str
    created_at: datetime


class SalesLine(SourceRecord):
    line_number: int
    sku: str
    quantity: PositiveQuantity
    unit_of_measure: str
    subtotal_cad: Money
    status: Literal["RESERVED", "CANCELLED"]


class SalesOrderView(SourceRecord):
    order_id: str
    version: int
    status: Literal["RESERVED", "CANCELLED"]
    proposal: OrderProposal
    lines: tuple[SalesLine, ...]
    reservations: tuple[ReservationView, ...]
    events: tuple[SalesEvent, ...]
    simulation_only: Literal[True] = True
    real_payment_processed: Literal[False] = False


class SalesAssessment(SourceRecord):
    assessment_id: str
    status: Literal["READY_TO_COMMIT", "RESERVED", "ALREADY_ORDERED", "ORDER_STATUS", "REJECTED"]
    proposal: OrderProposal | None = None
    order: SalesOrderView | None = None
    error_code: str | None = None
    assistant_message: str


class SalesActionResult(SourceRecord):
    order: SalesOrderView
    request_replayed: bool = False
    tool_name: str | None = None


class SalesError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)
