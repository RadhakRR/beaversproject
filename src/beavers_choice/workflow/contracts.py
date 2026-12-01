"""Typed journal/receipt data independent of SQLAlchemy."""

from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from beavers_choice.schemas.orchestration import SupervisorResponse, AgentRequest
from beavers_choice.schemas.tool_demo import ToolExecutionRecord
from beavers_choice.domain.models.records import InquiryRecord, InquiryState


class ExecutionBatch(BaseModel):
    agent_name: str | None = None
    success: bool = False
    duration_ms: float = Field(default=0, ge=0, allow_inf_nan=False)
    tools: tuple[ToolExecutionRecord, ...] = ()
    error_code: str | None = None


class RequestReceipt(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)
    request_key: str
    fingerprint: str
    workflow_id: str
    response: SupervisorResponse
    execution: ExecutionBatch


class JournalRequest(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)
    request_key: str
    fingerprint: str
    workflow_id: str
    status: Literal["PROCESSING", "COMPLETED", "INTERRUPTED"]
    attempts: int


class WorkflowInstanceRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    workflow_id: str
    inquiry_id: str | None
    customer_id: str
    session_id: str
    workflow_type: str
    current_state: InquiryState
    assigned_agent: str | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class WorkflowHistory(BaseModel):
    instance: WorkflowInstanceRecord
    events: tuple[dict, ...]
    executions: tuple[dict, ...]


class WorkflowRepository(Protocol):
    def bind_store(self, operational_identity: str) -> None: ...
    def get_request(self, request_key: str) -> JournalRequest | None: ...
    def processing_requests(self) -> tuple[JournalRequest, ...]: ...
    def reserve(self, request: AgentRequest, request_key: str, fingerprint: str, inquiry: InquiryRecord | None, *, workflow_type: str | None = None) -> str: ...
    def complete(self, receipt: RequestReceipt, *, recovered: bool = False) -> None: ...
    def validate_result(self, workflow_id: str, response: SupervisorResponse) -> None: ...
    def interrupt(self, request_key: str) -> None: ...
    def history(self, workflow_id: str, *, customer_id: str, session_id: str) -> WorkflowHistory | None: ...
    def history_for_inquiry(self, inquiry_id: str, *, customer_id: str, session_id: str) -> WorkflowHistory | None: ...


class ReceiptRepository(Protocol):
    def bind_store(self, journal_identity: str) -> None: ...
    def get(self, key: str) -> RequestReceipt | None: ...
    def add(self, receipt: RequestReceipt) -> None: ...
