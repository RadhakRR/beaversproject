"""Bound read/quote tools, with no model-selected prices or settlement capability."""

from dataclasses import dataclass, field
from datetime import date
from time import perf_counter

from smolagents import Tool

from beavers_choice.domain.models.quotations import QuotationError, SalesRequest
from beavers_choice.domain.services.quotations import QuotationService
from beavers_choice.schemas.tool_demo import ToolExecutionRecord


@dataclass
class QuotationToolContext:
    service: QuotationService
    request: SalesRequest
    owner: str
    as_of: date | None = None
    refresh: bool = False
    expected_revision: int | None = None
    max_calls: int = 2
    records: list[ToolExecutionRecord] = field(default_factory=list)

    def call(self, name):
        started = perf_counter()
        try:
            if (name, self.owner) not in {("assess_request_inventory", "inventory_supply"), ("calculate_quote", "quotation")}:
                raise QuotationError("QUOTATION_OWNER_MISMATCH")
            if len(self.records) >= self.max_calls:
                raise QuotationError("TOOL_LIMIT")
            value = (self.service.inventory.assess(self.request, as_of=self.as_of) if name == "assess_request_inventory" else
                     self.service.calculate(self.request, as_of=self.as_of, refresh=self.refresh,
                                            expected_revision=self.expected_revision))
            output = value.model_dump_json()
            record = dict(success=True)
        except QuotationError as error:
            output, record = '{"error_code":"'+error.code+'"}', dict(success=False, error_code=error.code)
        except Exception:
            output, record = '{"error_code":"QUOTATION_SERVICE_ERROR"}', dict(success=False, error_code="QUOTATION_SERVICE_ERROR")
        self.records.append(ToolExecutionRecord(sequence=len(self.records)+1, tool_name=name,
                            duration_ms=(perf_counter()-started)*1000, **record))
        return output


class AssessRequestInventoryTool(Tool):
    name = "assess_request_inventory"
    description = "Assess every line of the application-bound request against actual dated stock, aggregate shortage and supplier estimates. Does not reserve or purchase."
    inputs = {}
    output_type = "string"

    def __init__(self, context: QuotationToolContext):
        self.context = context
        super().__init__()

    def forward(self) -> str:
        return self.context.call(self.name)


class CalculateQuoteTool(Tool):
    name = "calculate_quote"
    description = "Calculate and save the bound multi-item quote using deterministic pricing, source evidence and explicit approval flags. No supplied prices, approvals or settlement arguments are accepted."
    inputs = {}
    output_type = "string"

    def __init__(self, context: QuotationToolContext):
        self.context = context
        super().__init__()

    def forward(self) -> str:
        return self.context.call(self.name)
