"""HTTP presentation contracts: customer content and optional diagnostics are separate."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from beavers_choice.domain.models.catalog import CatalogProduct
from beavers_choice.domain.models.records import InquiryRecord, MessageRecord
from beavers_choice.schemas.inquiries import InquiryResponse
from beavers_choice.schemas.orchestration import AgentRequest, ExecutionEvent
from beavers_choice.schemas.tool_demo import ToolExecutionRecord
from beavers_choice.workflow.contracts import WorkflowHistory, WorkflowInstanceRecord
from beavers_choice.domain.models.inventory import InventoryAssessment, InventoryCheckRecord, WarehouseRecord
from beavers_choice.domain.models.procurement import ProcurementAssessment, ProcurementHistoryItem, PurchaseOrderView
from beavers_choice.domain.models.logistics import LogisticsAssessment, LogisticsHistoryItem, DeliveryLane
from beavers_choice.domain.models.pricing import QuoteAssessment, QuoteView
from beavers_choice.domain.models.sales import SalesAssessment, SalesOrderView
from beavers_choice.domain.models.communication import CommunicationAssessment,OutboxMessage


class CommunicationList(BaseModel):
    messages: tuple[OutboxMessage,...]
    delivery_mode: Literal["SIMULATION_ONLY"]="SIMULATION_ONLY"


class SalesOrderList(BaseModel):
    orders: tuple[SalesOrderView, ...]
    sources_ready: bool


class QuoteList(BaseModel):
    quotes: tuple[QuoteView, ...]
    sources_ready: bool


class MessageRequest(AgentRequest):
    @model_validator(mode="after")
    def consistent_target(self):
        if self.new_inquiry and self.inquiry_id:
            raise ValueError("Choose a new inquiry or an existing inquiry")
        return self


class LogisticsHistoryList(BaseModel):
    assessments: tuple[LogisticsHistoryItem, ...]
    lanes: tuple[DeliveryLane, ...]
    sources_ready: bool


class CustomerOption(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    customer_id: str
    customer_name: str
    city: str | None
    preferred_currency: str


class CustomerList(BaseModel):
    customers: tuple[CustomerOption, ...]
    execution_mode: Literal["offline", "live"]


class ProductList(BaseModel):
    products: tuple[CatalogProduct, ...]


class InquiryList(BaseModel):
    inquiries: tuple[InquiryRecord, ...]


class InquiryView(BaseModel):
    inquiry: InquiryRecord
    messages: tuple[MessageRecord, ...]
    workflow: WorkflowInstanceRecord | None = None
    diagnostics: WorkflowHistory | None = None


class Diagnostics(BaseModel):
    selected_agent: str | None
    events: tuple[ExecutionEvent, ...]
    tools: tuple[ToolExecutionRecord, ...]


class MessageResponse(BaseModel):
    request_id: str
    status: Literal["COMPLETED", "UNSUPPORTED", "CLARIFICATION_REQUIRED", "REJECTED", "ERROR"]
    assistant_message: str
    inquiry: InquiryResponse | None = None
    inventory: InventoryAssessment | None = None
    procurement: ProcurementAssessment | None = None
    logistics: LogisticsAssessment | None = None
    pricing: QuoteAssessment | None = None
    sales: SalesAssessment | None = None
    communication: CommunicationAssessment | None = None
    workflow_id: str | None = None
    request_replayed: bool = False
    unavailable_capabilities: tuple[str, ...] = ()
    error_code: str | None = None
    diagnostics: Diagnostics | None = None


class ApiError(BaseModel):
    error_code: str
    message: str
    fields: tuple[str, ...] = Field(default=())


class WarehouseList(BaseModel):
    warehouses: tuple[WarehouseRecord, ...]


class InventoryCheckList(BaseModel):
    checks: tuple[InventoryCheckRecord, ...]


class ProcurementHistoryList(BaseModel):
    assessments: tuple[ProcurementHistoryItem, ...]
    orders: tuple[PurchaseOrderView, ...]
    sources_ready: bool = False
