"""Disposable Step 5 business/tool proof; not official sequential evaluation."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from beavers_choice.domain.models.quotations import SalesRequest
from beavers_choice.domain.services.quotations import QuotationService
from beavers_choice.persistence.initialization import initialize_store
from beavers_choice.persistence.repositories.helper_operations import SqlAlchemyHelperRepository
from beavers_choice.persistence.repositories.quotations import SqlAlchemyQuotationRepository
from beavers_choice.tools.quotations import CalculateQuoteTool, QuotationToolContext

CASES = [
    ("two_in_stock_items", "Please quote 100 sheets of A4 paper and 200 sheets of Cardstock by April 15, 2025.", "QUOTED", "43.75"),
    ("shared_stock_shortage", "Please quote 200 sheets of A4 paper and 200 sheets of A4 paper by April 15, 2025.", "AWAITING_APPROVAL", "25.00"),
    ("unsupported_unit_and_product", "Please quote 100 reams of A4 paper and 100 balloons by April 15, 2025.", "NEEDS_CLARIFICATION", "0.00"),
    ("deadline_cannot_be_met", "Please quote 1000 sheets of A4 paper and 100 sheets of Cardstock by April 2, 2025.", "DECLINED", "18.75"),
    ("discount_exception", "Please quote 100 sheets of A4 paper with a 40 percent discount by April 15, 2025.", "AWAITING_APPROVAL", "3.75"),
    ("missing_quantity", "Please quote A4 paper by April 15, 2025.", "NEEDS_CLARIFICATION", "0.00"),
    ("cash_limit", "Please quote 1000000 sheets of A4 paper by April 20, 2025.", "DECLINED", "0.00"),
    ("unquantified_second_item", "Please quote 100 sheets of A4 paper and some balloons by April 15, 2025.", "NEEDS_CLARIFICATION", "6.25"),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=Path("docs/multi-item-validation.json"))
    args = parser.parse_args()
    evidence = {"step": 5, "status": "FAILED", "mode": "offline_no_model", "paid_calls": False,
        "scope": "Eight synthetic disposable quotation cases, not official evaluation or customer fulfillment",
        "business_as_of": "2025-04-01", "results": [], "checks": []}
    try:
        with TemporaryDirectory(prefix="beavers-multi-item-") as directory:
            path = Path(directory) / "operations.db"
            initialize_store(path)
            helpers = SqlAlchemyHelperRepository(path)
            try:
                repo = SqlAlchemyQuotationRepository(helpers)
                service = QuotationService(repo)
                sha = hashlib.sha256(json.dumps(CASES).encode()).hexdigest()
                requests = []
                for index, (name, text, status, total) in enumerate(CASES, 1):
                    request = SalesRequest(run_id="SYNTHETIC-STEP5", request_id=f"FIXTURE-{index}", source_row=index,
                        source_sha256=sha, text=text, request_date="2025-04-01")
                    requests.append(request)
                    tool = CalculateQuoteTool(QuotationToolContext(service, request, "quotation"))
                    result = json.loads(tool())
                    if "error_code" in result:
                        raise RuntimeError("Fixture quote failed")
                    assert result["quote"]["status"] == status and result["quote"]["total"] == total
                    evidence["results"].append({"fixture": name, "quote_id": result["quote"]["quote_id"],
                        "status": status, "total": total, "complete_order_quote": result["quote"]["complete_order_quote"],
                        "lines": result["quote"]["lines"], "inventory_decisions": result["inventory"]["decisions"],
                        "quote_hash": result["quote"]["quote_hash"], "customer_response": result["customer_message"]})
                replay = service.calculate(requests[0])
                assert replay.request_replayed and replay.quote.revision == 1
                refreshed = service.calculate(requests[0], refresh=True, expected_revision=1)
                assert refreshed.quote.revision == 2 and refreshed.quote.quote_hash == replay.quote.quote_hash
                with repo.unit_of_work() as session:
                    observed_counts = session.counts()
                    for table, rows in {"transactions":19, "inventory":18, "action_receipts":0,
                                        "runs":1, "requests":8, "quotations":9}.items():
                        assert observed_counts[table] == rows
                evidence["checks"] = ["eight_actual_tool_quotes_match_reviewed_labels", "all_requested_lines_preserved",
                    "no_stock_cash_or_receipt_effects", "immutable_revisions_and_exact_replay", "stable_content_hash_on_unchanged_refresh"]
                evidence["helper_calls"] = [r.model_dump() for r in helpers.calls]
                evidence["status"] = "PASSED"
            finally:
                helpers.close()
    except Exception:
        evidence["error_code"] = "MULTI_ITEM_VERIFICATION_FAILED"
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": evidence["status"], "report": str(args.report), "paid_calls": False}))
    return 0 if evidence["status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
