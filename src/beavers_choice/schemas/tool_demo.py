"""Contracts for the Milestone 3 read-only tool-calling demonstration."""

from typing import Literal

from pydantic import BaseModel, Field

from beavers_choice.domain.models.catalog import CatalogLookupResult


class ToolExecutionRecord(BaseModel):
    sequence: int
    tool_name: str
    success: bool
    error_code: str | None = None
    duration_ms: float = Field(default=0, ge=0, allow_inf_nan=False)


class ToolDemoResult(BaseModel):
    mode: Literal["offline", "openai"]
    result: CatalogLookupResult
    tool_trace: list[ToolExecutionRecord]
