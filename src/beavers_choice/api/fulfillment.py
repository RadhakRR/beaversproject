"""Separate fulfillment HTTP namespace; scoped demo context never uses legacy customers."""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy.engine import make_url

from beavers_choice.domain.models.fulfillment import WorkflowCommand, WorkflowResult
from beavers_choice.domain.models.fulfillment_workspace import (
    FulfillmentInfo, FulfillmentRunView, InitializeWorkspace, OperatorRequestView,
    PublicRequestView, PublicWorkflowResponse, WorkspaceInitialized,
)
from beavers_choice.domain.models.helper_operations import HelperError
from beavers_choice.domain.models.initialization import InitializationError
from beavers_choice.domain.models.settlement import FinancialSnapshot, SettlementActor
from beavers_choice.domain.services.fulfillment_workspace import FulfillmentWorkspaceService, operator_workflow_result, public_workflow_result
from beavers_choice.persistence.initialization import initialize_store
from beavers_choice.workflow.fulfillment_entry import open_workflow

router=APIRouter(prefix='/fulfillment',tags=['Fulfillment - five-agent workspace'])


def database_path(settings):
    return Path(make_url(settings.fulfillment_database_url).database).resolve()


def workspace(request: Request) -> Iterator:
    settings=request.app.state.settings
    selected=settings.model_copy(update={'llm_enabled':settings.fulfillment_llm_enabled and settings.llm_enabled})
    try:
        with open_workflow(database_path(settings),settings=selected) as instance:
            yield instance
    except (InitializationError,HelperError):
        raise HTTPException(503,'Fulfillment storage is unavailable or incompatible. Initialize its isolated store explicitly.') from None


Workspace=Annotated[object,Depends(workspace)]


def selected_run(request:Request,run_id:str,
    header:Annotated[str,Header(alias='X-Fulfillment-Run',min_length=1,max_length=128)]):
    if header!=run_id or request.headers.get('X-Customer-ID') or request.headers.get('X-Session-ID'):
        raise HTTPException(403,'Select the matching fulfillment run; legacy customer/session headers cannot be reused.')
    return run_id


Run=Annotated[str,Depends(selected_run)]


def operator(actor:Annotated[str,Header(alias='X-Fulfillment-Actor',min_length=1,max_length=100)],
    role_header:Annotated[str,Header(alias='X-Fulfillment-Roles',min_length=1,max_length=150)]):
    roles=tuple(sorted(set(role.strip() for role in role_header.split(','))))
    if not actor.strip() or not set(roles).issubset({'operator','manager','sales_operator','warehouse_operator'}):
        raise HTTPException(403,'Select an explicit local fulfillment operator identity and role.')
    return SettlementActor(actor,roles)


Operator=Annotated[SettlementActor,Depends(operator)]


def check_command_scope(command,run_id,*,operator_access):
    for item in (command.request,command.stage,command.approval,command.acceptance):
        if item is not None and item.run_id!=run_id:raise HTTPException(403,'Command belongs to another fulfillment run.')
    if command.run_id is not None and command.run_id!=run_id:raise HTTPException(403,'Command belongs to another fulfillment run.')
    if not operator_access and command.operation not in ('QUOTE','STAGE','STATUS'):
        raise HTTPException(403,'This operation requires a separately selected local operator context.')


@router.get('/info',response_model=FulfillmentInfo)
def info(request:Request):
    settings=request.app.state.settings
    return FulfillmentInfo(default_workspace=settings.application_profile,
        execution_mode='live' if settings.fulfillment_llm_enabled else 'offline',
        live_enabled=settings.fulfillment_llm_enabled and settings.llm_enabled,
        store_exists=database_path(settings).is_file())


@router.post('/initialize',response_model=WorkspaceInitialized)
def initialize(body:InitializeWorkspace,actor:Operator,request:Request):
    try:
        report=initialize_store(database_path(request.app.state.settings))
        return WorkspaceInitialized(status=report.status)
    except InitializationError:
        raise HTTPException(503,'The isolated fulfillment store could not be initialized safely.') from None


@router.get('/runs/{run_id}',response_model=FulfillmentRunView)
def run_view(run_id:Run,workflow:Workspace):
    return workflow.repository.workspace_run(run_id)


@router.get('/runs/{run_id}/requests/{request_id}',response_model=PublicRequestView)
def request_view(request_id:str,run_id:Run,workflow:Workspace):
    try:return FulfillmentWorkspaceService(workflow.repository).request_view(run_id,request_id)
    except HelperError:raise HTTPException(404,'The request is unavailable in this fulfillment run.') from None


@router.get('/operator/runs/{run_id}/requests/{request_id}',response_model=OperatorRequestView)
def operator_view(request_id:str,run_id:Run,actor:Operator,workflow:Workspace,
    line_ids:Annotated[list[str]|None,Query(max_length=50)]=None,business_date:date|None=None):
    try:return FulfillmentWorkspaceService(workflow.repository).request_view(run_id,request_id,operator=True,
        line_ids=line_ids,business_date=business_date)
    except HelperError:raise HTTPException(404,'The request is unavailable in this fulfillment run.') from None


@router.get('/operator/financial',response_model=FinancialSnapshot)
def financial(actor:Operator,workflow:Workspace):
    return workflow.sales.financial()


@router.post('/runs/{run_id}/commands',response_model=PublicWorkflowResponse)
def command(body:WorkflowCommand,run_id:Run,workflow:Workspace,request:Request):
    check_command_scope(body,run_id,operator_access=False)
    if request.app.state.settings.fulfillment_llm_enabled and not request.app.state.settings.llm_enabled:
        raise HTTPException(409,'Fulfillment live mode is disabled by LLM_ENABLED=false.')
    return public_workflow_result(workflow.execute(body))


@router.post('/operator/runs/{run_id}/commands',response_model=WorkflowResult)
def operator_command(body:WorkflowCommand,run_id:Run,actor:Operator,workflow:Workspace,request:Request):
    check_command_scope(body,run_id,operator_access=True)
    if request.app.state.settings.fulfillment_llm_enabled and not request.app.state.settings.llm_enabled:
        raise HTTPException(409,'Fulfillment live mode is disabled by LLM_ENABLED=false.')
    return operator_workflow_result(workflow.execute(body,actor=actor))
