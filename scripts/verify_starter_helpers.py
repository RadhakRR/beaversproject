"""Offline tool/helper evidence in a disposable store; not official evaluation."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from beavers_choice.domain.models.helper_operations import ConfirmedHelperAction, HelperBatchRequest
from beavers_choice.domain.services.helper_operations import HelperService
from beavers_choice.persistence.initialization import DEFAULT_SOURCE, initialize_store
from beavers_choice.persistence.repositories.helper_operations import HELPERS, SqlAlchemyHelperRepository
from beavers_choice.tools.helper_operations import HelperToolContext, build_helper_tools


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=Path("docs/helper-validation.json"))
    args = parser.parse_args()
    evidence = {"step": 4, "status": "FAILED", "mode": "offline_no_model", "paid_calls": False,
                "scope": "Disposable low-level framework tool/helper validation, not customer fulfillment or official evaluation",
                "scripted_authorization": "Explicit synthetic manager and sales_operator capability for two fixture ledger lines",
                "source_sha256": hashlib.sha256((DEFAULT_SOURCE / "project_starter.py").read_bytes()).hexdigest(),
                "operations": [], "checks": []}
    try:
        with TemporaryDirectory(prefix="beavers-helper-verification-") as directory:
            path = Path(directory) / "operations.db"
            initialize_store(path)
            repo = SqlAlchemyHelperRepository(path)
            try:
                service = HelperService(repo)
                contexts = {owner: HelperToolContext(owner, service) for owner in
                            ("inventory_supply", "quotation", "sales_finance")}
                tools = {tool.name: tool for context in contexts.values() for tool in build_helper_tools(context)}
                def execute(name, payload=None):
                    result = json.loads(tools[name]() if payload is None else tools[name](request=payload))
                    if "error_code" in result:
                        raise RuntimeError("Fixture operation failed")
                    recorded = result
                    if name == "retrieve_quote_context":
                        recorded = {"operation": name, "data": {
                            "context_only": True, "matching": result["data"]["matching"],
                            "quote_count": len(result["data"]["quotes"]),
                            "historical_customer_text_omitted": True}}
                    evidence["operations"].append({"tool": name, "result": recorded})
                    return result["data"]
                execute("inspect_inventory", {"as_of_date": "2025-01-01"})
                before_stock = execute("inspect_item_stock", {"item_name": "A4 paper", "as_of_date": "2025-04-01"})
                execute("estimate_replenishment", {"input_date": "2025-04-01", "quantity": 100})
                execute("retrieve_quote_context", {"search_terms": ["paper"], "limit": 2})
                before_cash = execute("inspect_cash", {"as_of_date": "2025-04-01"})
                blocked = json.loads(tools["commit_authorized_settlement"]())
                assert blocked == {"error_code": "HELPER_ACTION_BLOCKED"}
                evidence["checks"].append("ordinary_model_write_blocked")
                batch = HelperBatchRequest.model_validate(dict(action_id="HELPER-FIXTURE-1", effective_date="2025-04-01", lines=[
                    dict(item_name="Recycled paper", transaction_type="stock_orders", quantity=10, price="0.80"),
                    dict(item_name="A4 paper", transaction_type="sales", quantity=2, price="0.20")]))
                authorized = HelperToolContext("sales_finance", service, confirmed_action=ConfirmedHelperAction(
                    batch, "synthetic-operator", ("manager", "sales_operator"), True))
                tools["commit_authorized_settlement"] = next(t for t in build_helper_tools(authorized)
                                                            if t.name == "commit_authorized_settlement")
                committed = execute("commit_authorized_settlement")
                replay = execute("commit_authorized_settlement")
                assert committed["transaction_ids"] == replay["transaction_ids"] and replay["request_replayed"]
                evidence["checks"].append("same_connection_ids_and_duplicate_free_receipt")
                report = execute("reconcile_finances", {"as_of_date": "2025-04-01"})
                after_stock = execute("inspect_item_stock", {"item_name": "A4 paper", "as_of_date": "2025-04-01"})
                assert before_cash["cash_balance"] == "45059.70" and report["cash_balance"] == "45059.10"
                assert report["inventory_value"] == "4941.00" and report["total_assets"] == "50000.10"
                assert before_stock["current_stock"] == 272 and after_stock["current_stock"] == 270
                evidence["checks"].extend(["actual_fixture_cash_and_stock_reconciled", "new_item_in_financial_valuation"])
                assert set(HELPERS) == {r.helper for r in repo.calls}
                evidence["helper_calls"] = [r.model_dump() for r in repo.calls]
                evidence["tool_calls"] = [r.model_dump() for c in [*contexts.values(), authorized] for r in c.records]
                evidence["checks"].append("all_seven_original_helpers_executed")
                evidence["status"] = "PASSED"
            finally:
                repo.close()
    except Exception:
        evidence["error_code"] = "HELPER_VERIFICATION_FAILED"
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": evidence["status"], "report": str(args.report), "paid_calls": False}))
    return 0 if evidence["status"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
