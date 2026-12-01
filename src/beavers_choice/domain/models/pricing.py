"""Typed synthetic pricing evidence, versioned quotations and human decisions."""
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from pydantic import Field, model_validator
from beavers_choice.domain.models.procurement import SourceRecord, Money, Cost, ApprovalCommand
from beavers_choice.domain.models.inventory import PositiveQuantity
from beavers_choice.domain.models.logistics import LogisticsAssessment, DeliveryOption
from beavers_choice.domain.models.records import utc_now
from beavers_choice.schemas.orchestration import InquiryDetails

Fraction = Annotated[Decimal, Field(ge=0, lt=1, max_digits=8, decimal_places=6, allow_inf_nan=False)]


class PriceRule(SourceRecord):
    price_rule_id: str
    sku: str
    customer_tier: str
    currency: Literal["CAD"]
    base_sell_price: Cost
    unit_cost_cad: Cost
    minimum_gross_margin_pct: Fraction
    effective_from: date
    effective_to: date

    @model_validator(mode="after")
    def dates(self):
        if self.effective_from > self.effective_to:
            raise ValueError("Price dates are reversed")
        return self


class VolumeDiscount(SourceRecord):
    discount_id: str
    min_qty: PositiveQuantity
    max_qty: PositiveQuantity
    discount_pct: Fraction
    description: str

    @model_validator(mode="after")
    def bounds(self):
        if self.min_qty > self.max_qty:
            raise ValueError("Quantity bounds are reversed")
        return self


class PricingProfile(SourceRecord):
    customer_id: str
    pricing_tier: Literal["Tier A", "Tier B", "Tier C", "Prospect"]


class HistoricalQuote(SourceRecord):
    quote_id: str
    customer_id: str
    sku: str
    quantity: PositiveQuantity
    quote_date: date
    unit_price_cad: Money
    volume_discount_pct: Fraction
    line_total_cad: Money
    freight_cad: Money
    customer_currency: Literal["CAD", "USD"]
    status: str
    source_warehouse: str
    validity_days: int = Field(ge=1, le=365)
    us_review_target: str
    note: str


class PricingPolicy(SourceRecord):
    max_discount: Fraction
    margin_floor: Fraction
    validity_days: int = Field(ge=1, le=365)


class QuoteOptions(SourceRecord):
    discount_pct: Fraction | None = None
    fx_date: date | None = None
    quote_date: date | None = None
    delivery_option_id: str | None = Field(default=None, min_length=1, max_length=128)
    quote_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def revision_identity(self):
        if (self.quote_id is None) != (self.expected_version is None):
            raise ValueError("Revision requires quote ID and expected version")
        return self


class QuoteCommand(SourceRecord):
    request_id: str = Field(min_length=1, max_length=128)
    inquiry_id: str | None = Field(default=None, min_length=1, max_length=128)
    details: InquiryDetails
    options: QuoteOptions = Field(default_factory=QuoteOptions)
    warehouse_id: str | None = Field(default=None, pattern=r"^WH-[A-Z0-9]+$")


class QuoteLine(SourceRecord):
    line_number: Literal[1] = 1
    sku: str
    unit_of_measure: str
    quantity: PositiveQuantity
    price_rule_id: str
    base_unit_price_cad: Cost
    discount_pct: Fraction
    unit_price_cad: Money
    unit_cost_cad: Cost
    subtotal_cad: Money
    cost_total_cad: Money
    gross_margin_fraction: Decimal
    required_margin_fraction: Fraction


class QuoteProposal(SourceRecord):
    quote_id: str
    revision: int = Field(ge=1)
    inquiry_id: str | None = None
    quote_date: date
    valid_until: date
    currency: Literal["CAD", "USD"]
    pricing_tier: str
    origin_warehouse_id: str | None = None
    lines: tuple[QuoteLine, ...]
    merchandise_cad: Money
    freight_cad: Money
    total_cad: Money
    merchandise: Money
    freight: Money
    total: Money
    fx_date: date | None = None
    fx_rate: Decimal
    discount_rationale: str
    approval_reasons: tuple[str, ...]
    approval_required: bool
    delivery: LogisticsAssessment
    selected_delivery: DeliveryOption
    historical_context: tuple[HistoricalQuote, ...]
    source_hash: str
    assumptions: tuple[str, ...]
    created_at: datetime = Field(default_factory=utc_now)
    simulation_only: Literal[True] = True
    reservation_created: Literal[False] = False


class QuoteAssessment(SourceRecord):
    assessment_id: str
    status: Literal["QUOTED", "APPROVAL_REQUIRED", "CLARIFICATION_REQUIRED", "NOT_READY", "NO_PRICE_RULE", "CONFLICTING_RULES", "NO_FEASIBLE_DELIVERY", "NO_DATED_FX"]
    quote: QuoteProposal | None = None
    assistant_message: str


class QuoteEvent(SourceRecord):
    event_id: int
    revision: int
    event_type: str
    actor: str
    request_id: str
    created_at: datetime


class QuoteView(SourceRecord):
    quote_id: str
    revision: int
    current_revision: int
    version: int
    stored_status: Literal["READY", "APPROVAL_REQUIRED", "APPROVED", "REJECTED"]
    effective_status: Literal["READY", "APPROVAL_REQUIRED", "APPROVED", "REJECTED", "EXPIRED", "SUPERSEDED"]
    quote: QuoteProposal
    events: tuple[QuoteEvent, ...]


class QuoteDecision(ApprovalCommand):
    pass


class QuoteActionResult(SourceRecord):
    quote: QuoteView
    request_replayed: bool = False


class PricingError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)
