"""Text-workflow commands and customer-safe facts, independent of legacy schemas."""

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import Field, field_validator, model_validator

from beavers_choice.domain.models.helper_operations import HelperError, HelperInput
from beavers_choice.domain.models.quotations import InventoryPlan, QuotationAssessment, SalesRequest
from beavers_choice.domain.models.settlement import (
    Acceptance, AdvanceCommand, AdvanceResult, Approval, CancelPendingCommand,
    FinancialSnapshot, FulfillmentResult, PlanApprovalCommand, SettlementPlan, StageSettlementCommand,
)

AGENT_IDS = ('orchestrator', 'inventory_supply', 'quotation', 'sales_finance', 'communication')
Outcome = Literal['RECEIVED','NEEDS_CLARIFICATION','DECLINED','QUOTED','AWAITING_APPROVAL',
    'AWAITING_ACCEPTANCE','AWAITING_SUPPLY','READY_TO_SETTLE','COMPLETED_SIMULATED',
    'PARTIAL_SIMULATED','CANCELLED','ERROR']


class FulfillmentError(HelperError):
    pass


class PublicLine(HelperInput):
    line_id: str
    description: str
    catalog_item: str | None = None
    quantity: int | None = Field(default=None, strict=True, gt=0)
    unit: str
    unit_price: Decimal | None = Field(default=None, ge=0, decimal_places=4, allow_inf_nan=False)
    discount_reason: str
    line_total: Decimal | None = Field(default=None, ge=0, decimal_places=2, allow_inf_nan=False)
    outcome: str
    availability: date | None = None
    explanation: str = ''
    reason_codes: tuple[str, ...] = ()


class CustomerResponse(HelperInput):
    request_id: str
    outcome: Outcome
    message: str
    public_lines: tuple[PublicLine, ...] = ()
    total: Decimal | None = None
    currency: Literal['SIMULATED_DOLLAR'] = 'SIMULATED_DOLLAR'
    reasons: tuple[str, ...] = ()
    simulation_only: Literal[True] = True


class WorkflowCommand(HelperInput):
    action_id: str = Field(strict=True, min_length=1, max_length=100)
    operation: Literal['QUOTE','STAGE','APPROVE','ACCEPT','ADVANCE','CANCEL','STATUS','FINANCIAL']
    request: SalesRequest | None = None
    stage: StageSettlementCommand | None = None
    approval: PlanApprovalCommand | None = None
    acceptance: Acceptance | None = None
    advance: AdvanceCommand | None = None
    cancel: CancelPendingCommand | None = None
    run_id: str | None = None
    request_id: str | None = None
    order_id: str | None = None
    as_of: date | None = None
    refresh: bool = Field(default=False, strict=True)
    expected_revision: int | None = Field(default=None, strict=True, ge=1)

    _date = field_validator('as_of',mode='before')(SalesRequest.strict_date.__func__)

    @model_validator(mode='after')
    def operation_contract(self):
        common = {'action_id','operation'}
        required = {'QUOTE':{'request'},'STAGE':{'stage'},'APPROVE':{'approval'},
            'ACCEPT':{'acceptance'},'ADVANCE':{'advance'},'CANCEL':{'cancel','run_id','request_id'},
            'STATUS':{'order_id','run_id','request_id'},'FINANCIAL':set()}[self.operation]
        allowed = common | required | ({'as_of','refresh','expected_revision'} if self.operation=='QUOTE' else set())
        provided={k for k in self.model_fields_set if getattr(self,k) is not None and not (k=='refresh' and self.refresh is False)}
        if provided - allowed or any(getattr(self,k) is None for k in required):
            raise ValueError('Fields must match the selected operation')
        if self.refresh != (self.expected_revision is not None):
            raise ValueError('Refresh requires its expected revision')
        for key in ('approval','acceptance','advance','cancel'):
            nested = getattr(self,key)
            if nested is not None and nested.action_id != self.action_id:
                raise ValueError('Nested business action must have the same action identity')
        return self


class AgentTrace(HelperInput):
    agent_id: Literal['orchestrator','inventory_supply','quotation','sales_finance','communication']
    tool_names: tuple[str, ...]
    model_calls: int
    success: bool
    error_code: str | None = None


class WorkflowToolTrace(HelperInput):
    agent_id: str
    tool_name: str
    helper_names: tuple[str, ...]
    checkpoint_reused: bool
    success: bool


class WorkflowResult(HelperInput):
    action_id: str
    operation: str
    success: bool
    mode: Literal['offline','live']
    model_id: str
    agent_ids: tuple[str, ...] = AGENT_IDS
    response: CustomerResponse
    inventory: InventoryPlan | None = None
    assessment: QuotationAssessment | None = None  # Operator-only, includes internal context.
    plan: SettlementPlan | None = None
    approval: Approval | None = None
    fulfillment: FulfillmentResult | None = None
    advance: AdvanceResult | None = None
    financial: FinancialSnapshot | None = None
    agent_trace: tuple[AgentTrace, ...] = ()
    tool_trace: tuple[WorkflowToolTrace, ...] = ()
    helper_call_names: tuple[str, ...] = ()
    error_code: str | None = None
    business_actions_may_have_committed: bool = False
    request_replayed: bool = False
