"""Public and operator workspace projections; never mix legacy customer contracts."""

from datetime import date
from typing import Literal
from decimal import Decimal
from pydantic import field_validator

from beavers_choice.domain.models.helper_operations import HelperInput
from beavers_choice.domain.models.fulfillment import AGENT_IDS, AgentTrace, CustomerResponse, WorkflowToolTrace
from beavers_choice.domain.models.quotations import SalesRequest
from beavers_choice.domain.models.settlement import AdvanceCommand, Approval, FinancialSnapshot, FulfillmentResult, SettlementPlan, StageSettlementCommand


class FulfillmentInfo(HelperInput):
    default_workspace: Literal['legacy','fulfillment']
    execution_mode: Literal['offline','live']
    live_enabled: bool
    store_exists: bool
    agent_ids: tuple[str, ...] = AGENT_IDS


class InitializeWorkspace(HelperInput):
    confirmation: Literal[True]
    _confirmation=field_validator('confirmation',mode='before')(AdvanceCommand._confirmation.__func__)


class WorkspaceInitialized(HelperInput):
    status: Literal['CREATED','REOPENED']


class PublicOffer(HelperInput):
    stage: StageSettlementCommand
    plan_hash: str
    sale_amount: Decimal
    required_approvals: tuple[str, ...]

    @classmethod
    def from_plan(cls, plan):
        if plan is None:return None
        return cls(stage=StageSettlementCommand(run_id=plan.run_id,request_id=plan.request_id,
            quote_id=plan.quote_id,quote_revision=plan.quote_revision,quote_hash=plan.quote_hash,
            business_date=plan.business_date,line_ids=tuple(l.line_id for l in plan.lines) if not plan.fully_fulfilled_scope else None,
            partial_consent=not plan.fully_fulfilled_scope),plan_hash=plan.plan_hash,sale_amount=plan.sale_amount,
            required_approvals=plan.required_approvals)


class PublicWorkflowResponse(HelperInput):
    action_id: str
    success: bool
    response: CustomerResponse
    offer: PublicOffer | None = None
    order_id: str | None = None
    order_version: int | None = None
    request_replayed: bool = False
    recovery_required: bool = False
    error_code: str | None = None


class RequestSummary(HelperInput):
    request_id: str
    source_row: int
    request_date: date
    outcome: str


class FulfillmentRunView(HelperInput):
    run_id: str
    business_date: date
    requests: tuple[RequestSummary, ...]


class PublicRequestView(HelperInput):
    request: SalesRequest
    response: CustomerResponse
    offer: PublicOffer | None = None
    order_id: str | None = None
    order_version: int | None = None
    latest_quote_revision: int | None = None
    quote_reference: StageSettlementCommand | None = None


class OperatorRequestView(HelperInput):
    public: PublicRequestView
    plan: SettlementPlan | None = None
    fulfillment: FulfillmentResult | None = None
    approvals: tuple[Approval, ...] = ()
    financial: FinancialSnapshot
    agent_trace: tuple[AgentTrace, ...] = ()
    tool_trace: tuple[WorkflowToolTrace, ...] = ()
