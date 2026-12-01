"""Explicit quote acceptance, plan approval and simulated financial outcomes."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator

from beavers_choice.domain.models.helper_operations import HelperError, HelperInput


class SettlementError(HelperError):
    pass


class StageSettlementCommand(HelperInput):
    run_id: str = Field(strict=True, min_length=1, max_length=128)
    request_id: str = Field(strict=True, min_length=1, max_length=128)
    quote_id: str = Field(strict=True, min_length=1, max_length=128)
    quote_revision: int = Field(strict=True, ge=1)
    quote_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    business_date: date
    line_ids: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=50)
    partial_consent: bool = Field(default=False, strict=True)

    @field_validator("business_date", mode="before")
    @classmethod
    def date_only(cls, value):
        if type(value) is not date and (not isinstance(value, str) or len(value) != 10):
            raise ValueError("An explicit ISO business date is required")
        return value

    @field_validator("line_ids")
    @classmethod
    def unique_lines(cls, value):
        if value is not None and len(set(value)) != len(value):
            raise ValueError("Duplicate accepted lines")
        return value


class Acceptance(StageSettlementCommand):
    action_id: str = Field(strict=True, min_length=1, max_length=100)
    plan_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmation: Literal[True]

    @field_validator("confirmation", mode="before")
    @classmethod
    def literal_confirmation(cls, value):
        if value is not True:
            raise ValueError("Separate explicit confirmation required")
        return value


class PlanApprovalCommand(Acceptance):
    scope: Literal["PURCHASE", "PRICING_EXCEPTION"]
    approved: bool = Field(strict=True)


class AdvanceCommand(HelperInput):
    action_id: str = Field(strict=True, min_length=1, max_length=100)
    business_date: date
    confirmation: Literal[True]

    _date = field_validator("business_date", mode="before")(StageSettlementCommand.date_only.__func__)
    _confirmation = field_validator("confirmation", mode="before")(Acceptance.literal_confirmation.__func__)


class CancelPendingCommand(AdvanceCommand):
    order_id: str
    expected_version: int = Field(strict=True, ge=1)


@dataclass(frozen=True)
class SettlementActor:
    """Trusted local application context; never an LLM tool input or real auth."""
    actor: str
    roles: tuple[str, ...]


class SettlementPlanLine(HelperInput):
    line_id: str
    item_name: str
    quantity: int = Field(strict=True, gt=0)
    unit: str
    held_units: int = Field(strict=True, ge=0)
    purchase_quantity: int = Field(strict=True, ge=0)
    purchase_cost: Decimal = Field(ge=0, decimal_places=2)
    available_date: date
    sale_amount: Decimal = Field(gt=0, decimal_places=2)


class SettlementPlan(HelperInput):
    run_id: str
    request_id: str
    quote_id: str
    quote_revision: int
    quote_hash: str
    plan_hash: str
    evidence_hash: str
    business_date: date
    due_date: date
    need_by: date
    lines: tuple[SettlementPlanLine, ...]
    required_approvals: tuple[Literal["PURCHASE", "PRICING_EXCEPTION"], ...]
    sale_amount: Decimal
    purchase_cost: Decimal
    fully_fulfilled_scope: bool
    remainder_line_ids: tuple[str, ...]


class Approval(HelperInput):
    approval_id: str
    run_id: str
    request_id: str
    scope: Literal["PURCHASE", "PRICING_EXCEPTION"]
    plan_hash: str
    approved: bool
    actor: str
    simulated: Literal[True] = True
    request_replayed: bool = False


class TransactionIntent(HelperInput):
    action_id: str
    request_id: str
    order_id: str
    line_id: str
    type: Literal['stock_orders','sales']
    item: str
    quantity: int = Field(strict=True,gt=0)
    amount: Decimal = Field(gt=0,decimal_places=2,allow_inf_nan=False)
    effective_at: str


class SupplyCommitment(HelperInput):
    commitment_id: str
    request_id: str
    order_id: str
    line_id: str
    catalog_item: str
    purchase_quantity: int = Field(strict=True,gt=0)
    encumbered_cost: Decimal = Field(gt=0,decimal_places=2,allow_inf_nan=False)
    available_at: str
    scheduled_receipt_date: date
    need_by: date
    status: Literal['PENDING','RECEIVED_SIMULATED','CANCELLED']
    plan_hash: str
    approval_id: str


class FulfillmentLine(HelperInput):
    line_id: str
    catalog_item: str
    quantity: int
    unit: str = 'unit'
    transaction_ids: tuple[int, ...]
    sale_amount: Decimal
    settled_at: str


class FulfillmentResult(HelperInput):
    order_id: str
    run_id: str
    request_id: str
    version: int
    status: Literal["AWAITING_SUPPLY", "READY_TO_SETTLE", "COMPLETED_SIMULATED", "PARTIAL_SIMULATED", "CANCELLED"]
    plan: SettlementPlan  # Internal evidence, not the public customer projection.
    lines: tuple[FulfillmentLine, ...] = ()
    transaction_ids: tuple[int, ...] = ()
    supply_commitments: tuple[SupplyCommitment, ...] = ()
    sale_amount: Decimal | None = None
    purchase_amount: Decimal | None = None
    handling_cash_before: Decimal
    handling_cash_after: Decimal
    settlement_cash_before: Decimal | None = None
    settlement_cash_after: Decimal | None = None
    attributable_cash_delta: Decimal | None = None
    customer_message: str
    simulation_only: Literal[True] = True
    request_replayed: bool = False


class FinancialSnapshot(HelperInput):
    as_of: str
    currency: Literal["SIMULATED_DOLLAR"] = "SIMULATED_DOLLAR"
    cash_balance: Decimal = Field(ge=0,decimal_places=2,allow_inf_nan=False)
    encumbered_cash: Decimal = Field(ge=0,decimal_places=2,allow_inf_nan=False)
    spendable_cash: Decimal = Field(ge=0,decimal_places=2,allow_inf_nan=False)
    inventory_value: Decimal = Field(ge=0,decimal_places=2,allow_inf_nan=False)
    total_assets: Decimal = Field(ge=0,decimal_places=2,allow_inf_nan=False)
    ledger_version: int
    completed_orders: int
    partial_orders: int


class AdvanceResult(HelperInput):
    business_date: date
    settled_orders: tuple[FulfillmentResult, ...]
    financial: FinancialSnapshot
    request_replayed: bool = False


class ActionReceipt(HelperInput):
    action_id: str
    fingerprint: str = Field(pattern=r'^[a-f0-9]{64}$')
    kind: str
    result: dict
