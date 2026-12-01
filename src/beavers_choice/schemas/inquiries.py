"""Customer-facing inquiry result; execution traces stay in AgentExecutionResult."""

from typing import Literal

from pydantic import ConfigDict

from beavers_choice.domain.models.catalog import CatalogProduct
from beavers_choice.domain.models.knowledge import KnowledgeSource
from beavers_choice.domain.models.records import Intent, InquiryState
from beavers_choice.schemas.orchestration import AgentRequest, InquiryDetails


class InquiryRequest(AgentRequest):
    """A message plus selected customer/session and optional existing inquiry ID."""


class InquiryResponse(InquiryDetails):
    model_config = ConfigDict(frozen=True, extra="forbid")
    inquiry_id: str
    session_id: str
    customer_id: str
    intent: Intent
    status: InquiryState
    missing_fields: tuple[str, ...] = ()
    products: tuple[CatalogProduct, ...] = ()
    unavailable_capabilities: tuple[str, ...] = ()
    knowledge_status: Literal["RETRIEVED", "NO_MATCHES", "NOT_CONFIGURED"] = "NOT_CONFIGURED"
    knowledge_sources: tuple[KnowledgeSource, ...] = ()
    assistant_message: str
    next_action: Literal["CLARIFY", "INVENTORY_CHECK", "INFORMATION_PROVIDED", "UNAVAILABLE", "CANCELLED"]
