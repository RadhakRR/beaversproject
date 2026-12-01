"""Official evaluation evidence, independent of the legacy golden-scenario report."""

from datetime import date
from decimal import Decimal
from typing import Literal
from pydantic import Field

from beavers_choice.domain.models.helper_operations import HelperError, HelperInput
from beavers_choice.domain.models.fulfillment import CustomerResponse, Outcome
from beavers_choice.domain.models.quotations import InventoryDecision, QuotationLine, RequestLine


class EvaluationError(HelperError):
    pass


class EvaluationInputRow(HelperInput):
    source_row: int = Field(ge=1,le=20)
    raw_fields: dict[str,str|None]
    request_date: date | None
    error_code: str | None = None


class LineEvaluationEvidence(HelperInput):
    request_line: RequestLine
    inventory_decision: InventoryDecision
    quotation_line: QuotationLine | None = None


class EvaluationResult(HelperInput):
    run_id: str
    request_id: str
    source_row: int = Field(ge=1,le=20)
    execution_index: int = Field(ge=1,le=20)
    source_sha256: str
    source_metadata: dict[str,str|None]
    request_text: str
    raw_request_date: str | None
    request_date: date | None
    need_by: date | None = None
    execution_mode: Literal['OFFLINE_DETERMINISTIC'] = 'OFFLINE_DETERMINISTIC'
    model_identifier: Literal['offline-fulfillment-v1'] = 'offline-fulfillment-v1'
    decision_policy_version: str
    final_status: Outcome
    fully_fulfilled: bool
    requested_line_count: int | None
    resolved_line_count: int | None
    fulfilled_line_count: int
    customer_response: CustomerResponse
    response_as_of: str | None = None
    quote_id: str | None = None
    quote_revision: int | None = None
    quote_complete: bool = False
    quote_amount: Decimal | None = None
    priced_subtotal: Decimal | None = None
    sale_amount: Decimal | None = None
    purchase_amount: Decimal | None = None
    handling_cash_before: Decimal | None = None
    handling_cash_after: Decimal | None = None
    handling_cash_delta: Decimal | None = None
    handling_as_of: str | None = None
    settlement_at: str | None = None
    settlement_cash_before: Decimal | None = None
    settlement_cash_after: Decimal | None = None
    attributable_cash_delta: Decimal | None = None
    transaction_ids: tuple[int,...] = ()
    reasons: tuple[str,...] = ()
    safe_error_code: str | None = None
    line_evidence: tuple[LineEvaluationEvidence,...] = ()


class EvaluationCriterion(HelperInput):
    criterion: str
    required: int
    actual: int
    met: bool


class OfficialEvaluationReport(HelperInput):
    run_id: str
    dataset_kind: Literal['OFFICIAL_20','SYNTHETIC_TEST_20']
    execution_status: Literal['COMPLETED','COMPLETED_WITH_ERRORS']
    assessment_status: Literal['MET','NOT_MET']
    evidence_integrity: Literal['PASSED','FAILED']
    source_sha256: str
    source_rows: int
    result_rows: int
    completed_requests: int
    partial_requests: int
    cash_changing_requests: int
    legitimately_unfulfilled_requests: int
    error_requests: int
    outcome_counts: dict[str,int]
    criteria: tuple[EvaluationCriterion,...]
    initial_cash: Decimal
    final_cash: Decimal
    new_sales_revenue: Decimal
    new_purchase_cost: Decimal
    final_settlement_date: date
    observed_agent_ids: tuple[str,...]
    observed_helper_names: tuple[str,...]
    decision_policy_version: str
    execution_mode: Literal['OFFLINE_DETERMINISTIC'] = 'OFFLINE_DETERMINISTIC'
    model_identifier: Literal['offline-fulfillment-v1'] = 'offline-fulfillment-v1'
    paid_calls: Literal[False] = False
    live_provider: Literal['UNVERIFIED'] = 'UNVERIFIED'
    findings: tuple[str,...]
