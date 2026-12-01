"""Validated domain entry points for starter helpers; no model owns ledger authority."""

from datetime import date, datetime, time, timezone

from pydantic import ValidationError

from beavers_choice.domain.helper_repository import HelperRepository
from beavers_choice.domain.models.helper_operations import (
    ConfirmedHelperAction, DeliveryReadRequest, HelperError, HelperObservation,
    HistoryReadRequest, InventoryReadRequest, StockReadRequest,
)


def normalize_cutoff(value: str) -> str:
    """Dates include their whole day; offset timestamps normalize to naive UTC."""
    try:
        if len(value) == 10:
            instant = datetime.combine(date.fromisoformat(value), time.max)
        else:
            if "T" not in value:
                raise ValueError("An ISO date or datetime is required")
            instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if instant.tzinfo is not None:
                instant = instant.astimezone(timezone.utc).replace(tzinfo=None)
        return instant.isoformat(timespec="microseconds")
    except (ValueError, TypeError, OverflowError):
        raise HelperError("INVALID_DATE") from None


class HelperService:
    def __init__(self, repository: HelperRepository):
        self.repository = repository

    def _item(self, name):
        if name not in self.repository.catalog_names:
            raise HelperError("UNKNOWN_ITEM")

    def read(self, operation: str, payload: dict) -> HelperObservation:
        try:
            if operation == "inspect_inventory":
                request = InventoryReadRequest.model_validate(payload)
                data = self.repository.inventory(normalize_cutoff(request.as_of_date))
            elif operation == "inspect_item_stock":
                request = StockReadRequest.model_validate(payload)
                self._item(request.item_name)
                data = self.repository.stock(request.item_name, normalize_cutoff(request.as_of_date))
            elif operation == "estimate_replenishment":
                request = DeliveryReadRequest.model_validate(payload)
                date = normalize_cutoff(request.input_date)[:10]
                data = self.repository.delivery(date, request.quantity)
            elif operation == "retrieve_quote_context":
                request = HistoryReadRequest.model_validate(payload)
                data = self.repository.history(request.search_terms, request.limit)
            elif operation in {"inspect_cash", "reconcile_finances"}:
                request = InventoryReadRequest.model_validate(payload)
                cutoff = normalize_cutoff(request.as_of_date)
                data = self.repository.cash(cutoff) if operation == "inspect_cash" else self.repository.financial_report(cutoff)
            else:
                raise HelperError("UNKNOWN_OPERATION")
            return HelperObservation(operation=operation, data=data)
        except ValidationError:
            raise HelperError("INVALID_TOOL_INPUT") from None

    def commit(self, action: ConfirmedHelperAction) -> HelperObservation:
        # This is low-level authorized fixture/adapter access. It does not imply
        # quote acceptance, supplier scheduling, or completed customer fulfillment.
        if not isinstance(action, ConfirmedHelperAction) or action.confirmation is not True or not action.actor:
            raise HelperError("HELPER_ACTION_BLOCKED")
        required = {"manager" if line.transaction_type == "stock_orders" else "sales_operator"
                    for line in action.batch.lines}
        if not required.issubset(action.roles):
            raise HelperError("HELPER_ROLE_REQUIRED")
        for line in action.batch.lines:
            self._item(line.item_name)
        effective_at = normalize_cutoff(action.batch.effective_date)
        return HelperObservation(operation="commit_authorized_settlement",
                                 data=self.repository.commit(action.batch, effective_at))
