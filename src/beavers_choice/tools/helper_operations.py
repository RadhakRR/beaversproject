"""Real smolagents tools with typed requests, owner checks and bounded safe traces."""

from dataclasses import dataclass, field
from time import perf_counter

from smolagents import Tool

from beavers_choice.domain.models.helper_operations import ConfirmedHelperAction, HelperError
from beavers_choice.domain.services.helper_operations import HelperService
from beavers_choice.schemas.tool_demo import ToolExecutionRecord

OWNERS = {"inventory_supply": ("inspect_inventory", "inspect_item_stock", "estimate_replenishment"),
          "quotation": ("retrieve_quote_context",),
          "sales_finance": ("inspect_cash", "reconcile_finances", "commit_authorized_settlement")}


@dataclass
class HelperToolContext:
    owner: str
    service: HelperService
    max_calls: int = 10
    confirmed_action: ConfirmedHelperAction | None = None
    records: list[ToolExecutionRecord] = field(default_factory=list)

    def call(self, name, request=None):
        started = perf_counter()
        try:
            if name not in OWNERS.get(self.owner, ()):
                raise HelperError("HELPER_OWNER_MISMATCH")
            if len(self.records) >= self.max_calls:
                raise HelperError("TOOL_LIMIT")
            if name == "commit_authorized_settlement":
                if self.confirmed_action is None:
                    raise HelperError("HELPER_ACTION_BLOCKED")
                result = self.service.commit(self.confirmed_action)
            else:
                result = self.service.read(name, request)
            record = dict(success=True)
        except HelperError as error:
            record = dict(success=False, error_code=error.code)
            return_value = '{"error_code":"' + error.code + '"}'
        except Exception:
            record = dict(success=False, error_code="HELPER_SERVICE_ERROR")
            return_value = '{"error_code":"HELPER_SERVICE_ERROR"}'
        else:
            return_value = result.model_dump_json()
        self.records.append(ToolExecutionRecord(sequence=len(self.records) + 1, tool_name=name,
                            duration_ms=(perf_counter() - started) * 1000, **record))
        return return_value


class ReadHelperTool(Tool):
    output_type = "string"

    def __init__(self, context: HelperToolContext, name: str):
        self.context, self.name = context, name
        descriptions = {
            "inspect_inventory": "Read get_all_inventory. Request: as_of_date ISO date/timestamp. Returns actual positive stock.",
            "inspect_item_stock": "Read get_stock_level. Request: item_name exact catalog name, as_of_date ISO date/timestamp.",
            "estimate_replenishment": "Read get_supplier_delivery_date. Request: input_date ISO date/timestamp, quantity positive integer.",
            "retrieve_quote_context": "Read search_quote_history. Request: search_terms list of strings and optional limit 1-20. Internal context only; all terms must match.",
            "inspect_cash": "Read get_cash_balance. Request: as_of_date ISO date/timestamp. Internal company evidence, not customer content.",
            "reconcile_finances": "Read generate_financial_report and its nested cash/stock helpers. Request: as_of_date ISO date/timestamp. Internal evidence only.",
        }
        self.description = descriptions[name]
        self.inputs = {"request": {"type": "object", "description": self.description}}
        super().__init__()

    def forward(self, request: dict) -> str:
        return self.context.call(self.name, request)


class CommitHelperTool(Tool):
    name = "commit_authorized_settlement"
    description = "Call create_transaction only for an application-bound confirmed helper batch. Blocked in ordinary model contexts; not customer checkout."
    inputs = {}
    output_type = "string"

    def __init__(self, context: HelperToolContext):
        self.context = context
        super().__init__()

    def forward(self) -> str:
        return self.context.call(self.name)


def build_helper_tools(context: HelperToolContext) -> list[Tool]:
    if context.owner not in OWNERS or isinstance(context.max_calls, bool) or not 1 <= context.max_calls <= 100:
        raise ValueError("Invalid helper tool context")
    if context.confirmed_action is not None and context.owner != "sales_finance":
        raise ValueError("Only Sales & Finance can hold an action capability")
    return [CommitHelperTool(context) if name == "commit_authorized_settlement" else ReadHelperTool(context, name)
            for name in OWNERS[context.owner]]
