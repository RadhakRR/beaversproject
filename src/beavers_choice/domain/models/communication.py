"""Grounded synthetic outbox content and explicit human action contracts."""
from datetime import datetime
from typing import Literal
from pydantic import Field, field_validator
from beavers_choice.domain.models.procurement import SourceRecord, ApprovalCommand
from beavers_choice.domain.models.records import utc_now

MessageKind = Literal["CLARIFICATION", "QUOTATION", "APPROVAL_UPDATE", "ORDER_CONFIRMATION", "DELIVERY_UPDATE", "FOLLOW_UP"]
SourceType = Literal["INQUIRY", "QUOTE", "ORDER", "DELIVERY"]
OutboxStatus = Literal["DRAFT", "APPROVED", "SENT_SIMULATED", "FAILED"]


class DraftCommand(SourceRecord):
    request_id: str = Field(min_length=1, max_length=128)
    kind: MessageKind
    source_type: SourceType
    source_id: str = Field(min_length=1, max_length=128)
    expected_source_version: str | None = Field(default=None, min_length=1, max_length=128)
    source_event_id: int | None = Field(default=None, ge=1, strict=True)


class SourceReference(SourceRecord):
    source_type: SourceType
    source_id: str
    source_version: str
    source_event_id: int | None = None
    source_event_type: str | None = None
    inquiry_id: str | None = None
    quote_id: str | None = None
    quote_revision: int | None = None
    order_id: str | None = None
    delivery_assessment_id: str | None = None


class MessageDraft(SourceRecord):
    message_id: str
    kind: MessageKind
    recipient_customer_id: str
    recipient_name: str
    source: SourceReference
    subject: str
    body: str
    public_facts: dict[str, str]
    source_hash: str
    notification_key: str
    created_at: datetime = Field(default_factory=utc_now)
    delivery_mode: Literal["SIMULATION_ONLY"] = "SIMULATION_ONLY"


class CommunicationEvent(SourceRecord):
    event_id: int
    event_type: str
    actor: str
    request_id: str
    created_at: datetime


class SimulatedDelivery(SourceRecord):
    delivery_id: str
    message_id: str
    content_hash: str
    recorded_at: datetime
    delivery_mode: Literal["SIMULATED"] = "SIMULATED"
    delivered_to_live_recipient: Literal[False] = False


class OutboxMessage(SourceRecord):
    message_id: str
    version: int
    status: OutboxStatus
    draft: MessageDraft
    events: tuple[CommunicationEvent, ...]
    delivery: SimulatedDelivery | None = None
    simulation_only: Literal[True] = True
    real_email_sent: Literal[False] = False


class HistorySummary(SourceRecord):
    message_id: str
    kind: MessageKind
    status: OutboxStatus


class CommunicationAssessment(SourceRecord):
    assessment_id: str
    status: Literal["DRAFT_READY", "DRAFTED", "ALREADY_EXISTS", "REJECTED"]
    draft: MessageDraft | None = None
    message: OutboxMessage | None = None
    history: tuple[HistorySummary, ...] = ()
    error_code: str | None = None
    assistant_message: str


class ApproveMessage(SourceRecord):
    request_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=1, strict=True)
    confirmation: Literal[True]
    _confirmed = field_validator("confirmation", mode="before")(ApprovalCommand.explicit_confirmation.__func__)


class SimulateSend(ApproveMessage):
    simulation_result: Literal["SUCCESS", "FAILURE"]


class CommunicationActionResult(SourceRecord):
    message: OutboxMessage
    request_replayed: bool = False
    tool_name: str | None = None


class CommunicationError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)
