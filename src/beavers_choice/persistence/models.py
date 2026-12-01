"""Initial operational schema. Workflow tables belong to a separate repository."""

from datetime import date, datetime, timezone

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, Float, ForeignKey, JSON, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from beavers_choice.domain.models.records import utc_now


class UTCDateTime(TypeDecorator[datetime]):
    """SQLite stores naive UTC; callers always receive timezone-aware UTC."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError("Naive timestamps are not allowed")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=timezone.utc) if value is not None else None


class Base(DeclarativeBase):
    pass


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, onupdate=utc_now)


class Customer(Timestamps, Base):
    __tablename__ = "customers"
    __table_args__ = (CheckConstraint("length(preferred_currency) = 3", name="ck_customer_currency"),)

    customer_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    customer_name: Mapped[str] = mapped_column(String, index=True)
    country: Mapped[str] = mapped_column(String)
    province_state: Mapped[str | None] = mapped_column(String)
    city: Mapped[str | None] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, index=True)
    preferred_currency: Mapped[str] = mapped_column(String(3))
    contact_email: Mapped[str | None] = mapped_column(String)


class Product(Timestamps, Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("paper_weight_gsm IS NULL OR paper_weight_gsm > 0", name="ck_product_weight"),
        CheckConstraint("recycled_content_pct IS NULL OR recycled_content_pct BETWEEN 0 AND 100",
                        name="ck_product_recycled"),
        CheckConstraint("active IN (0, 1)", name="ck_product_active"),
    )

    product_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    sku: Mapped[str] = mapped_column(String(128), unique=True)
    product_name: Mapped[str] = mapped_column(String, index=True)
    category: Mapped[str] = mapped_column(String, index=True)
    description: Mapped[str | None] = mapped_column(Text)
    unit_of_measure: Mapped[str] = mapped_column(String)
    paper_size: Mapped[str | None] = mapped_column(String, index=True)
    paper_weight_gsm: Mapped[int | None] = mapped_column()
    recycled_content_pct: Mapped[float | None] = mapped_column(Float)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Inquiry(Timestamps, Base):
    __tablename__ = "inquiries"
    __table_args__ = (
        CheckConstraint("quantity IS NULL OR quantity > 0", name="ck_inquiry_quantity"),
        CheckConstraint("status IN ('NEW','IDENTIFIED','CLARIFICATION_REQUIRED',"
                        "'READY_FOR_INVENTORY','CANCELLED','ERROR')", name="ck_inquiry_status"),
        CheckConstraint("intent IN ('PRODUCT_INFORMATION','PRODUCT_SEARCH','NEW_QUOTE_REQUEST',"
                        "'INVENTORY_INQUIRY','ORDER_STATUS_INQUIRY','GENERAL_INQUIRY','UNKNOWN')",
                        name="ck_inquiry_intent"),
        CheckConstraint("currency IS NULL OR length(currency) = 3", name="ck_inquiry_currency"),
    )

    inquiry_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.customer_id"), index=True)
    product_sku: Mapped[str | None] = mapped_column(ForeignKey("products.sku"), index=True)
    requested_product_description: Mapped[str | None] = mapped_column(Text)
    quantity: Mapped[float | None] = mapped_column(Float)
    unit_of_measure: Mapped[str | None] = mapped_column(String)
    delivery_location: Mapped[str | None] = mapped_column(String)
    requested_delivery_date: Mapped[date | None] = mapped_column(Date)
    currency: Mapped[str | None] = mapped_column(String(3))
    intent: Mapped[str] = mapped_column(String, default="UNKNOWN")
    status: Mapped[str] = mapped_column(String, default="NEW", index=True)
    missing_fields: Mapped[list[str]] = mapped_column(JSON, default=list)


class InquiryMessage(Base):
    __tablename__ = "inquiry_messages"
    __table_args__ = (CheckConstraint("role IN ('user','assistant','system')", name="ck_message_role"),)

    message_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    inquiry_id: Mapped[str] = mapped_column(ForeignKey("inquiries.inquiry_id"), index=True)
    role: Mapped[str] = mapped_column(String)
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class KnowledgeDocument(Timestamps, Base):
    __tablename__ = "knowledge_documents"

    document_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    title: Mapped[str] = mapped_column(String)
    category: Mapped[str] = mapped_column(String, index=True)
    content: Mapped[str] = mapped_column(Text)
    source_name: Mapped[str] = mapped_column(String, index=True)
