"""Explicit fulfillment workspace. Presentation calls HTTP only, never a model or DB."""

from datetime import date
import hashlib
import re
from uuid import uuid4

import streamlit as st
from pydantic import ValidationError
from beavers_choice.domain.models.fulfillment import WorkflowCommand, WorkflowResult
from beavers_choice.domain.models.quotations import SalesRequest
from beavers_choice.domain.models.settlement import Acceptance, AdvanceCommand, CancelPendingCommand, PlanApprovalCommand
from beavers_choice.domain.models.fulfillment_workspace import PublicOffer
from beavers_choice.ui.client import ApiClientError
from beavers_choice.ui.fulfillment_client import FulfillmentClient

ROLE_OPTIONS={'Operator (read/setup)':('operator',),'Manager':('manager',),
    'Sales operator':('sales_operator',),'Warehouse operator':('warehouse_operator',),
    'Sales and warehouse operator':('sales_operator','warehouse_operator')}
SAFE_REJECTIONS={'SETTLEMENT_ROLE_REQUIRED','PLAN_APPROVAL_REQUIRED','QUOTE_EVIDENCE_STALE',
    'QUOTE_EXPIRED_OR_NOT_YET_VALID','PLAN_HASH_MISMATCH','QUOTE_VERSION_CONFLICT',
    'QUOTE_NOT_CURRENT','DELIVERY_DEADLINE_UNFEASIBLE','DUE_SETTLEMENTS_REQUIRED'}


def render_fulfillment(origin, info):
    st.subheader('Fulfillment - five-agent workflow')
    st.caption('Isolated simulation. Quotes do not approve purchases or accept sales. No real payment or shipment is performed.')
    st.info('Offline: deterministic agent execution with real database tools.' if info.execution_mode=='offline' else
        'Live: the configured model provider is selected for agent commands.')
    if 'fulfillment_run' not in st.session_state:
        st.session_state.fulfillment_run=st.query_params.get('fulfillment_run','RUN-'+uuid4().hex[:16])
    run_id=st.sidebar.text_input('Fulfillment run',key='fulfillment_run',max_chars=80)
    if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,79}',run_id):
        st.error('Use letters, numbers, underscores or hyphens for the run name.');return
    if st.session_state.get('fulfillment_scope')!=run_id:
        previous=st.session_state.get('fulfillment_scope')
        for key in ('fulfillment_pending','fulfillment_result','fulfillment_error','fulfillment_select','fulfillment_navigate','fulfillment_scopes'):
            st.session_state.pop(key,None)
        if previous:st.query_params.pop('fulfillment_request',None)
        st.session_state.fulfillment_scope=run_id
    st.query_params['fulfillment_run']=run_id
    operator=st.sidebar.radio('Fulfillment view',['Customer view','Operator view'],key='fulfillment_view')=='Operator view'
    actor='';roles=()
    if operator:
        st.sidebar.caption('Local demo roles simulate supervised actions; this is not production authentication.')
        actor=st.sidebar.text_input('Fulfillment operator',value='local-operator',key='fulfillment_actor',max_chars=100)
        chosen=st.sidebar.selectbox('Fulfillment role',list(ROLE_OPTIONS),key='fulfillment_role')
        roles=ROLE_OPTIONS[chosen]
    client=FulfillmentClient(origin,run_id,actor=actor,roles=roles)
    if not info.store_exists:
        st.info('The isolated fulfillment store needs explicit initialization. Select Operator view to initialize it.')
        if operator:
            ack=st.checkbox('Initialize the separate fulfillment store; preserve existing stores',key='fulfillment_setup_ack')
            if st.button('Initialize fulfillment store',disabled=not ack or not actor.strip(),key='fulfillment_setup'):
                try:client.initialize()
                except ApiClientError as error:st.error(str(error))
                else:st.rerun()
        return

    def execute(command, *, privileged=False, frozen=None):
        context=frozen or dict(actor=actor,roles=roles,operator=privileged)
        st.session_state.fulfillment_pending=(command,context)
        target=FulfillmentClient(origin,run_id,actor=context['actor'],roles=context['roles'])
        try:
            with st.spinner('Running the bound fulfillment command...'):
                result=target.execute(command,operator=context['operator'])
        except ApiClientError as error:
            st.session_state.fulfillment_error=str(error)
            if not error.retryable:st.session_state.fulfillment_pending=None
        else:
            st.session_state.fulfillment_result=result
            if result.success and command.operation=='STAGE' and isinstance(result,WorkflowResult) and result.plan:
                scopes=st.session_state.get('fulfillment_scopes',{})
                scopes[result.plan.request_id]=tuple(l.line_id for l in result.plan.lines)
                st.session_state.fulfillment_scopes=scopes
            if result.success and command.operation=='QUOTE':
                st.session_state.get('fulfillment_scopes',{}).pop(command.request.request_id,None)
            if result.success:
                st.session_state.fulfillment_pending=None
                st.session_state.fulfillment_error=None
            else:
                st.session_state.fulfillment_error='Command failed: '+(result.error_code or 'OPERATOR_REVIEW_REQUIRED')
                if result.error_code in SAFE_REJECTIONS:st.session_state.fulfillment_pending=None
            request_id=(command.request.request_id if command.request else
                command.stage.request_id if command.stage else command.approval.request_id if command.approval else
                command.acceptance.request_id if command.acceptance else command.request_id)
            if request_id:
                st.query_params['fulfillment_request']=request_id
                st.session_state.fulfillment_navigate=request_id
        st.rerun()

    if st.session_state.get('fulfillment_error'):st.error(st.session_state.fulfillment_error)
    pending=st.session_state.get('fulfillment_pending')
    if pending:
        st.warning('A command is pending. Retry its exact saved payload and original operator context before another action.')
        last=st.session_state.get('fulfillment_result')
        if isinstance(last,WorkflowResult) and last.business_actions_may_have_committed:
            st.warning('A business action may already have committed. Review the saved order; an exact retry uses its receipt and does not post it twice.')
        if st.button('Retry pending fulfillment action',disabled=pending[1]['operator'] and not operator,key='fulfillment_retry'):
            execute(pending[0],frozen=pending[1])
    try:run=client.run()
    except ApiClientError as error:st.error(str(error));return
    st.caption(f'Run: {run_id} | Current simulation date: {run.business_date}. Keep this URL to restore saved requests.')
    current=max(date(2025,4,1),run.business_date)
    if st.session_state.get('fulfillment_date',current)<run.business_date:st.session_state.fulfillment_date=current
    simulation_date=st.date_input('Fulfillment simulation date',value=current,key='fulfillment_date')
    with st.form('fulfillment_quote_form'):
        text=st.text_area('Multi-item customer request',value='Please quote 100 sheets of A4 paper and 200 sheets of Cardstock by April 15, 2025.',
            key='fulfillment_text',max_chars=16000)
        partial=st.checkbox('Allow a separately confirmed subset of whole request lines',key='fulfillment_partial_policy')
        submit=st.form_submit_button('Prepare fulfillment quote',disabled=bool(pending))
    if submit:
        used={r.source_row for r in run.requests};slot=next((i for i in range(1,21) if i not in used),None)
        if slot is None:st.error('This manual run has 20 requests. Select a new run to continue.')
        else:
            try:
                request=SalesRequest(run_id=run_id,request_id='REQ-'+uuid4().hex,source_row=slot,
                    source_sha256=hashlib.sha256(('MANUAL-UI-RUN:'+run_id).encode()).hexdigest(),text=text,
                    request_date=simulation_date,fulfillment_policy='EXPLICIT_PARTIAL' if partial else 'ALL_OR_NOTHING')
                execute(WorkflowCommand(action_id='QUOTE-'+uuid4().hex,operation='QUOTE',request=request))
            except ValidationError:st.error('Enter a nonempty request and a valid simulation date.')
    ids=[r.request_id for r in run.requests]
    if ids:
        navigate=st.session_state.pop('fulfillment_navigate',None)
        requested=st.query_params.get('fulfillment_request')
        if navigate in ids:st.session_state.fulfillment_select=navigate
        elif st.session_state.get('fulfillment_select') not in ids:
            st.session_state.fulfillment_select=requested if requested in ids else ids[-1]
        selected=st.selectbox('Saved fulfillment request',ids,key='fulfillment_select')
        st.query_params['fulfillment_request']=selected
        try:
            scoped_lines=st.session_state.get('fulfillment_scopes',{}).get(selected) if operator else None
            saved=client.request_view(selected,operator=operator,line_ids=scoped_lines,business_date=simulation_date)
        except ApiClientError as error:st.error(str(error));return
        view=saved.public if operator else saved
        st.text(view.response.message)
        st.dataframe([line.model_dump(mode='json') for line in view.response.public_lines],hide_index=True)
        st.metric('Fulfillment outcome',view.response.outcome)
        if st.button('Refresh saved fulfillment view',key='fulfillment_refresh_view'):st.rerun()
        if not view.order_id and st.button('Refresh quotation evidence',disabled=bool(pending),key='fulfillment_requote'):
            execute(WorkflowCommand(action_id='REQUOTE-'+uuid4().hex,operation='QUOTE',request=view.request,
                refresh=True,expected_revision=view.latest_quote_revision,as_of=simulation_date))
        if operator:
            _operator_request(client,view,saved,roles,actor,simulation_date,pending,execute)
    else:st.info('Prepare a quote to start this manual run. Official evaluation data is not processed by this workspace.')
    if operator:
        _finance(client,roles,actor,simulation_date,pending,execute)


def _operator_request(client,view,saved,roles,actor,simulation_date,pending,execute):
    plan=saved.plan
    offer=PublicOffer.from_plan(plan) if plan and not view.order_id else view.offer
    scope=client.run_id+'_'+view.request.request_id+'_'+str(view.latest_quote_revision)
    if view.request.fulfillment_policy=='EXPLICIT_PARTIAL' and not view.order_id:
        choices=[line.line_id for line in view.response.public_lines if line.unit_price is not None]
        subset=st.multiselect('Whole lines to stage',choices,key='fulfillment_subset_'+scope)
        partial_ack=st.checkbox('I explicitly consent to the selected partial scope',key='fulfillment_partial_ack_'+scope)
        if st.button('Stage selected lines',disabled=bool(pending) or not subset or not partial_ack,key='fulfillment_stage_'+scope):
            stage=view.quote_reference.model_copy(update={'business_date':simulation_date,'line_ids':tuple(subset),'partial_consent':True})
            execute(WorkflowCommand(action_id='STAGE-'+uuid4().hex,operation='STAGE',stage=stage),privileged=True)
    if plan and not view.order_id:
        with st.expander('Operator stock and supply plan'):
            st.json(plan.model_dump(mode='json'))
        if offer.required_approvals:
            scope_choice=st.selectbox('Plan approval scope',list(offer.required_approvals),key='fulfillment_approval_scope_'+scope)
            decision=st.selectbox('Manager decision',['Approve','Reject'],key='fulfillment_decision_'+scope)
            ack=st.checkbox('I reviewed this exact plan and confirm the manager decision',key='fulfillment_approval_ack_'+plan.plan_hash)
            if saved.approvals:st.json([a.model_dump(mode='json') for a in saved.approvals])
            if st.button('Record plan decision',disabled=bool(pending) or not ack or 'manager' not in roles or not actor.strip(),key='fulfillment_approve'):
                action='APP-'+uuid4().hex
                approval=PlanApprovalCommand(**offer.stage.model_dump(),action_id=action,plan_hash=offer.plan_hash,
                    confirmation=True,scope=scope_choice,approved=decision=='Approve')
                execute(WorkflowCommand(action_id=action,operation='APPROVE',approval=approval),privileged=True)
        approved={a.scope:a.approved for a in saved.approvals if a.plan_hash==offer.plan_hash}
        approvals_ok=all(approved.get(s) is True for s in offer.required_approvals)
        ack=st.checkbox('The customer accepts these exact quote terms and selected lines',key='fulfillment_accept_ack_'+offer.plan_hash)
        warehouse_needed=bool(plan.purchase_cost and plan.due_date==plan.business_date)
        disabled=bool(pending) or not ack or not approvals_ok or 'sales_operator' not in roles or not actor.strip()
        disabled=disabled or (warehouse_needed and 'warehouse_operator' not in roles)
        if st.button('Accept fulfillment quote',disabled=disabled,key='fulfillment_accept'):
            action='ACCEPT-'+uuid4().hex
            accepted=Acceptance(**offer.stage.model_dump(),action_id=action,plan_hash=offer.plan_hash,confirmation=True)
            execute(WorkflowCommand(action_id=action,operation='ACCEPT',acceptance=accepted),privileged=True)
    if view.order_id:
        st.caption(f'Order: {view.order_id} | Version {view.order_version}')
        if saved.fulfillment and saved.fulfillment.status=='AWAITING_SUPPLY':
            cancel_ack=st.checkbox('Cancel this pending order before its scheduled receipt',key='fulfillment_cancel_ack_'+view.order_id)
            if st.button('Cancel pending fulfillment order',disabled=bool(pending) or not cancel_ack or 'sales_operator' not in roles,key='fulfillment_cancel'):
                action='CANCEL-'+uuid4().hex
                cancel=CancelPendingCommand(action_id=action,order_id=view.order_id,expected_version=view.order_version,
                    business_date=simulation_date,confirmation=True)
                execute(WorkflowCommand(action_id=action,operation='CANCEL',cancel=cancel,run_id=client.run_id,
                    request_id=view.request.request_id),privileged=True)
    with st.expander('Actual fulfillment agent and tool traces'):
        st.json([trace.model_dump(mode='json') for trace in saved.agent_trace])
        st.json([trace.model_dump(mode='json') for trace in saved.tool_trace])


def _finance(client,roles,actor,simulation_date,pending,execute):
    st.subheader('Operator finance and supply')
    st.caption('Balances and supply advancement apply to the entire isolated store, across all fulfillment runs.')
    try:financial=client.financial()
    except ApiClientError as error:st.error(str(error));return
    columns=st.columns(3)
    columns[0].metric('Simulated cash',str(financial.cash_balance))
    columns[1].metric('Committed purchase cash',str(financial.encumbered_cash))
    columns[2].metric('Spendable simulated cash',str(financial.spendable_cash))
    st.write(f'Inventory value: {financial.inventory_value} | Assets: {financial.total_assets} | Completed: {financial.completed_orders} | Partial: {financial.partial_orders}')
    advance_date=st.date_input('Advance supply through date',value=max(simulation_date,date.fromisoformat(financial.as_of[:10])),key='fulfillment_advance_date')
    ack=st.checkbox('I confirm receipt and settlement of all eligible approved supply commitments through this date',key='fulfillment_advance_ack_'+advance_date.isoformat())
    disabled=bool(pending) or not ack or not {'sales_operator','warehouse_operator'}.issubset(roles) or not actor.strip()
    if st.button('Advance approved supply',disabled=disabled,key='fulfillment_advance'):
        action='ADVANCE-'+uuid4().hex
        advance=AdvanceCommand(action_id=action,business_date=advance_date,confirmation=True)
        execute(WorkflowCommand(action_id=action,operation='ADVANCE',advance=advance),privileged=True)
