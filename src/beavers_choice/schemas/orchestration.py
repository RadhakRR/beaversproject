"""Framework-independent registry and supervisor contracts."""

from datetime import date
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from beavers_choice.schemas.tool_demo import ToolExecutionRecord

Identifier = Annotated[str, Field(min_length=1, max_length=128)]
CapabilityName = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]*$")]


class Capability(StrEnum):
    CATALOG_LOOKUP_DEMO = "CATALOG_LOOKUP_DEMO"
    INQUIRY_INTAKE = "INQUIRY_INTAKE"
    PRODUCT_INFORMATION = "PRODUCT_INFORMATION"
    PRODUCT_SEARCH = "PRODUCT_SEARCH"
    INVENTORY_CHECK = "INVENTORY_CHECK"
    SUPPLIER_REPLENISHMENT = "SUPPLIER_REPLENISHMENT"
    QUOTATION_GENERATION = "QUOTATION_GENERATION"
    ORDER_PLACEMENT = "ORDER_PLACEMENT"
    ORDER_STATUS = "ORDER_STATUS"
    DELIVERY_ESTIMATE = "DELIVERY_ESTIMATE"
    OUTBOUND_COMMUNICATION = "OUTBOUND_COMMUNICATION"


class ImplementationStatus(StrEnum):
    IMPLEMENTED = "IMPLEMENTED"
    NOT_IMPLEMENTED = "NOT_IMPLEMENTED"


class AgentMetadata(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)
    agent_id: Identifier
    name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    capabilities: tuple[CapabilityName, ...] = Field(min_length=1)
    supported_intents: tuple[CapabilityName, ...] = ()
    implementation_status: ImplementationStatus
    available_tools: tuple[Identifier, ...] = ()

    @field_validator("capabilities", "supported_intents", "available_tools")
    @classmethod
    def unique_values(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)):
            raise ValueError("Registry metadata values must be unique")
        return values


class CustomerSession(BaseModel):
    """Caller-established simulated session, supplied independently of request fields."""
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)
    session_id: Identifier
    customer_id: Identifier


class InquiryDetails(BaseModel):
    """Validated inquiry details shared by requests and inquiry processing."""
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)
    product_sku: Identifier | None = None
    requested_product_description: str | None = None
    quantity: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    unit_of_measure: str | None = None
    delivery_location: str | None = None
    requested_delivery_date: date | None = None
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")


class AgentRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)
    request_id: Identifier
    session_id: Identifier
    customer_id: Identifier
    message: str = Field(min_length=1, max_length=10000)
    requested_capability: CapabilityName | None = None
    inquiry_id: Identifier | None = None
    new_inquiry: bool = False
    details: InquiryDetails = Field(default_factory=InquiryDetails)


class AgentExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    agent_id: Identifier
    request_id: Identifier
    session_id: Identifier
    customer_id: Identifier
    success: bool
    data: dict[str, JsonValue] = Field(default_factory=dict)
    tool_trace: tuple[ToolExecutionRecord, ...] = ()


class RoutingDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    intent: str
    capabilities: tuple[str, ...]


class ExecutionEvent(BaseModel):
    """Per-response diagnostic events; durable journaling belongs to Milestone 6."""
    sequence: int
    event_type: Literal[
        "RECEIVED", "SESSION_VALIDATED", "ROUTED", "AGENT_STARTED", "AGENT_COMPLETED",
        "UNSUPPORTED", "CLARIFICATION_REQUIRED", "REJECTED", "ERROR",
    ]
    agent_id: str | None = None


class SupervisorResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    request: AgentRequest
    status: Literal["COMPLETED", "UNSUPPORTED", "CLARIFICATION_REQUIRED", "REJECTED", "ERROR"]
    intent: str
    selected_agent: str | None = None
    requested_capabilities: tuple[str, ...] = ()
    unavailable_capabilities: tuple[str, ...] = ()
    assistant_message: str
    error_code: str | None = None
    result: AgentExecutionResult | None = None
    execution_events: tuple[ExecutionEvent, ...] = ()
    workflow_id: str | None = None
    request_replayed: bool = False
