"""Validated catalog lookup contracts shared by services and tool adapters."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CatalogLookupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    sku: str = Field(min_length=1, max_length=128, strict=True)


class CatalogProduct(BaseModel):
    """Catalog specifications only; no prices or inventory quantities."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)
    sku: str
    product_name: str
    category: str
    unit_of_measure: str
    paper_size: str | None
    paper_weight_gsm: int | None
    recycled_content_pct: float | None


class CatalogLookupResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    found: bool
    product: CatalogProduct | None = None
    error_code: Literal["PRODUCT_NOT_FOUND", "INVALID_INPUT", "CATALOG_UNAVAILABLE"] | None = None
