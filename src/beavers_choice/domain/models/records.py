"""Validated storage contracts, independent of SQLAlchemy or agent frameworks."""

from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Identifier = Annotated[str, Field(min_length=1, max_length=128)]
RequiredText = Annotated[str, Field(min_length=1)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
InquiryState = Literal[
    "NEW", "IDENTIFIED", "CLARIFICATION_REQUIRED", "READY_FOR_INVENTORY", "CANCELLED", "ERROR"
]
Intent = Literal[
    "PRODUCT_INFORMATION", "PRODUCT_SEARCH", "NEW_QUOTE_REQUEST", "INVENTORY_INQUIRY",
    "ORDER_STATUS_INQUIRY", "GENERAL_INQUIRY", "UNKNOWN"
]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Record(BaseModel):
    model_config = ConfigDict(from_attributes=True, str_strip_whitespace=True, extra="forbid")

    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @field_validator("created_at", "updated_at")
    @classmethod
    def utc_timestamp(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("Timestamps must include a timezone")
        return value.astimezone(timezone.utc)


class CustomerRecord(Record):
    customer_id: Identifier
    customer_name: RequiredText
    country: RequiredText
    province_state: str | None = None
    city: str | None = None
    status: RequiredText
    preferred_currency: Currency
    contact_email: str | None = None


class ProductRecord(Record):
    product_id: Identifier
    sku: Identifier
    product_name: RequiredText
    category: RequiredText
    description: str | None = None
    unit_of_measure: RequiredText
    paper_size: str | None = None
    paper_weight_gsm: int | None = Field(default=None, gt=0)
    recycled_content_pct: float | None = Field(default=None, ge=0, le=100)
    active: bool = True


class InquiryRecord(Record):
    inquiry_id: Identifier
    session_id: Identifier
    customer_id: Identifier
    product_sku: Identifier | None = None
    requested_product_description: str | None = None
    quantity: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    unit_of_measure: str | None = None
    delivery_location: str | None = None
    requested_delivery_date: date | None = None
    currency: Currency | None = None
    intent: Intent = "UNKNOWN"
    status: InquiryState = "NEW"
    missing_fields: list[str] = Field(default_factory=list)


class MessageRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True, str_strip_whitespace=True, extra="forbid")

    message_id: Identifier
    inquiry_id: Identifier
    role: Literal["user", "assistant", "system"]
    message: RequiredText
    created_at: datetime = Field(default_factory=utc_now)

    _utc_timestamp = field_validator("created_at")(Record.utc_timestamp.__func__)


class KnowledgeDocumentRecord(Record):
    document_id: Identifier
    title: RequiredText
    category: RequiredText
    content: RequiredText
    source_name: RequiredText
