"""Read-only workspace views and explicit public projections of real workflow results."""

from datetime import date

from beavers_choice.domain.models.helper_operations import HelperError
from beavers_choice.domain.models.fulfillment import FulfillmentError
from beavers_choice.domain.models.fulfillment_workspace import OperatorRequestView, PublicOffer, PublicRequestView, PublicWorkflowResponse
from beavers_choice.domain.models.settlement import StageSettlementCommand
from beavers_choice.domain.services.public_response import PublicResponseService
from beavers_choice.domain.services.settlement import SettlementService


def offer_from_plan(plan):
    return PublicOffer.from_plan(plan)


def public_workflow_result(result):
    return PublicWorkflowResponse(action_id=result.action_id,success=result.success,response=result.response,
        offer=offer_from_plan(result.plan),order_id=result.fulfillment.order_id if result.fulfillment else None,
        order_version=result.fulfillment.version if result.fulfillment else None,request_replayed=result.request_replayed,
        recovery_required=result.business_actions_may_have_committed,error_code=result.error_code)


def operator_workflow_result(result):
    if result.assessment:
        quote=result.assessment.quote.model_copy(update={'historical_context':()})
        result=result.model_copy(update={'assessment':result.assessment.model_copy(update={'quote':quote})})
    return result


class FulfillmentWorkspaceService:
    def __init__(self, repository):
        self.repository=repository
        self.sales=SettlementService(repository.settlement)
        self.public=PublicResponseService()

    def request_view(self, run_id, request_id, *, operator=False, line_ids=None, business_date=None):
        request,assessment,order,latest=self.repository.workspace_request(run_id,request_id)
        if assessment is None:raise FulfillmentError('FULFILLMENT_REQUEST_INCOMPLETE')
        plan=None
        if order is not None:plan=order.plan
        elif line_ids or (assessment.quote.complete_order_quote and assessment.quote.status in ('QUOTED','AWAITING_APPROVAL')):
            try:
                plan=self.sales.stage(StageSettlementCommand(run_id=run_id,request_id=request_id,
                    quote_id=assessment.quote.quote_id,quote_revision=assessment.quote.revision,
                    quote_hash=assessment.quote.quote_hash,business_date=business_date or max(request.request_date,
                        date.fromisoformat(self.repository.business_date())),line_ids=tuple(line_ids) if line_ids else None,
                    partial_consent=bool(line_ids)))
            except HelperError:
                assessment=assessment.model_copy(update={'evidence_current':False})
        response=self.public.render(assessment=assessment,plan=plan,fulfillment=order,request_id=request_id)
        view=PublicRequestView(request=request,response=response,offer=offer_from_plan(plan) if order is None else None,
            order_id=order.order_id if order else None,order_version=order.version if order else None,
            latest_quote_revision=assessment.quote.revision,
            quote_reference=StageSettlementCommand(run_id=run_id,request_id=request_id,quote_id=assessment.quote.quote_id,
                quote_revision=assessment.quote.revision,quote_hash=assessment.quote.quote_hash,
                business_date=max(request.request_date,date.fromisoformat(self.repository.business_date()))))
        if not operator:return view
        return OperatorRequestView(public=view,plan=plan,fulfillment=order,
            approvals=self.repository.workspace_approvals(plan) if plan else (),financial=self.sales.financial(),
            agent_trace=latest.agent_trace if latest else (),tool_trace=latest.tool_trace if latest else ())
