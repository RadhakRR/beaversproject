"""Execute the real smolagents tools and supplied helper functions without a model."""

from concurrent.futures import ThreadPoolExecutor
import contextlib
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

from beavers_choice.domain.models.helper_operations import (
    ConfirmedHelperAction, HelperBatchRequest, HelperError,
)
from beavers_choice.domain.services.helper_operations import HelperService, normalize_cutoff
from beavers_choice.persistence.initialization import DEFAULT_SOURCE, initialize_store
from beavers_choice.persistence.repositories.helper_operations import HELPERS, SqlAlchemyHelperRepository
from beavers_choice.tools.helper_operations import HelperToolContext, build_helper_tools


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    path = tmp_path_factory.mktemp("helper-template") / "operations.db"
    initialize_store(path)
    return path


@pytest.fixture
def backend(template, tmp_path):
    path = tmp_path / "operations.db"
    shutil.copy2(template, path)
    repository = SqlAlchemyHelperRepository(path)
    yield path, repository, HelperService(repository)
    repository.close()


def tools(owner, service, action=None, budget=10):
    context = HelperToolContext(owner, service, budget, action)
    return {tool.name: tool for tool in build_helper_tools(context)}, context


def batch(action_id="ACTION-1", lines=None, date="2025-04-01"):
    return HelperBatchRequest.model_validate(dict(action_id=action_id, effective_date=date, lines=lines or [
        dict(item_name="Recycled paper", transaction_type="stock_orders", quantity=10, price="0.80"),
        dict(item_name="A4 paper", transaction_type="sales", quantity=2, price="0.20")]))


def confirmed(request):
    return ConfirmedHelperAction(request, "synthetic-operator", ("manager", "sales_operator"), True)


def counts(path):
    with contextlib.closing(sqlite3.connect(path)) as connection:
        return tuple(connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                     for name in ("transactions", "action_receipts", "inventory"))


def test_all_seven_actual_helpers_executed_through_framework_tools(backend):
    path, repo, service = backend
    inventory, _ = tools("inventory_supply", service)
    stock = json.loads(inventory["inspect_item_stock"](request={"item_name": "A4 paper", "as_of_date": "2025-01-01"}))
    assert stock["data"]["current_stock"] == 272  # Inclusive same-day normalization.
    assert len(json.loads(inventory["inspect_inventory"](request={"as_of_date": "2025-01-01"}))["data"]["stock"]) == 18
    assert json.loads(inventory["estimate_replenishment"](request={"input_date": "2025-04-01", "quantity": 100}))["data"]["available_date"] == "2025-04-02"
    quotation, _ = tools("quotation", service)
    assert json.loads(quotation["retrieve_quote_context"](request={"search_terms": ["paper"], "limit": 2}))["data"]["quotes"]
    finance, _ = tools("sales_finance", service, confirmed(batch()))
    assert json.loads(finance["inspect_cash"](request={"as_of_date": "2025-04-01"}))["data"]["cash_balance"] == "45059.70"
    committed = json.loads(finance["commit_authorized_settlement"]())["data"]
    assert committed["transaction_ids"] == [20, 21]
    assert committed["cash_after"] == "45059.10"
    report = json.loads(finance["reconcile_finances"](request={"as_of_date": "2025-04-01"}))["data"]
    assert report["cash_balance"] == "45059.10" and report["inventory_value"] == "4941.00"
    assert set(HELPERS) == {call.helper for call in repo.calls}
    assert all(call.success for call in repo.calls)
    assert all(Path(function.__code__.co_filename).resolve() == (DEFAULT_SOURCE / "project_starter.py").resolve()
               for function in repo._original.values())
    with contextlib.closing(sqlite3.connect(path)) as connection:
        rows = connection.execute("SELECT rowid,item_name,units FROM transactions WHERE rowid IN (20,21)").fetchall()
    assert rows == [(20, "Recycled paper", 10.0), (21, "A4 paper", 2.0)]


def test_nested_financial_calls_and_funding_filter(backend):
    _, repo, service = backend
    result = service.read("reconcile_finances", {"as_of_date": "2025-04-01"})
    assert len([r for r in repo.calls if r.helper == "get_stock_level"]) == 18
    assert any(r.helper == "get_cash_balance" for r in repo.calls)
    assert result.data["total_assets"] == "50000.00"
    assert all(r["item_name"] is not None for r in result.data["top_selling_products"])
    assert result.data["warnings"]


def test_replay_restores_receipt_and_changed_payload_conflicts(backend):
    path, repo, service = backend
    first = service.commit(confirmed(batch())).data
    count = counts(path)
    second = service.commit(confirmed(batch())).data
    assert second["request_replayed"] is True and second["transaction_ids"] == first["transaction_ids"]
    assert counts(path) == count
    request = batch().model_copy(update={"effective_date": "2025-04-02"})
    with pytest.raises(HelperError, match="HELPER_ACTION_CONFLICT"):
        service.commit(confirmed(request))
    assert counts(path) == count


def test_mid_batch_failure_rolls_back_actual_helper_inserts_and_reference(backend):
    path, repo, service = backend
    before = counts(path)
    original = repo._original["create_transaction"]
    count = 0
    def fail_second(*args):
        nonlocal count
        identifier = original(*args)
        count += 1
        if count == 2:
            raise RuntimeError("PRIVATE-TRANSACTION-MARKER")
        return identifier
    repo._original["create_transaction"] = fail_second
    with pytest.raises(HelperError, match="HELPER_EXECUTION_FAILED"):
        service.commit(confirmed(batch()))
    assert count == 2 and counts(path) == before
    assert service.read("inspect_cash", {"as_of_date": "2025-04-01"}).data["cash_balance"] == "45059.70"


def test_cash_error_returning_zero_is_not_accepted(backend, monkeypatch, capsys):
    path, repo, service = backend
    original = repo._globals["pd"].read_sql
    def broken(query, *args, **kwargs):
        if str(query).startswith("SELECT * FROM transactions"):
            raise RuntimeError("PRIVATE-CASH-MARKER")
        return original(query, *args, **kwargs)
    monkeypatch.setattr(repo._globals["pd"], "read_sql", broken)
    finance, context = tools("sales_finance", service)
    result = json.loads(finance["inspect_cash"](request={"as_of_date": "2025-04-01"}))
    assert result == {"error_code": "FINANCIAL_EVIDENCE_UNAVAILABLE"}
    assert not context.records[0].success
    assert "PRIVATE-CASH-MARKER" not in str(capsys.readouterr())
    assert counts(path) == (19, 0, 18)


@pytest.mark.parametrize("payload", [
    {"as_of_date": "not a date"}, {"as_of_date": "2025-02-30"},
    {"as_of_date": "2025-01-01", "sql": "SELECT secret"}, {"as_of_date": 20250101},
])
def test_invalid_dates_and_extra_fields_never_call_helpers(backend, payload):
    _, repo, service = backend
    finance, _ = tools("sales_finance", service)
    result = json.loads(finance["inspect_cash"](request=payload))
    assert "error_code" in result and not repo.calls


@pytest.mark.parametrize("quantity", [0, -1, True, 1.5, "10"])
def test_invalid_delivery_quantity_never_uses_today_fallback(backend, quantity):
    _, repo, service = backend
    inventory, _ = tools("inventory_supply", service)
    assert json.loads(inventory["estimate_replenishment"](request={"input_date": "2025-04-01", "quantity": quantity}))["error_code"] == "INVALID_TOOL_INPUT"
    assert not repo.calls


@pytest.mark.parametrize("quantity,expected", [(10, "2025-04-01"), (11, "2025-04-02"),
    (100, "2025-04-02"), (101, "2025-04-05"), (1000, "2025-04-05"), (1001, "2025-04-08")])
def test_real_supplier_helper_boundaries(backend, quantity, expected, capsys):
    _, _, service = backend
    result = service.read("estimate_replenishment", {"input_date": "2025-04-01", "quantity": quantity})
    assert result.data["available_date"] == expected
    assert capsys.readouterr().out == ""


def test_model_write_blocked_owner_and_budget_enforced(backend):
    path, repo, service = backend
    finance, context = tools("sales_finance", service)
    assert json.loads(finance["commit_authorized_settlement"]())["error_code"] == "HELPER_ACTION_BLOCKED"
    assert not repo.calls and counts(path) == (19, 0, 18)
    assert json.loads(context.call("inspect_inventory", {"as_of_date": "2025-04-01"}))["error_code"] == "HELPER_OWNER_MISMATCH"
    inventory, context = tools("inventory_supply", service, budget=1)
    inventory["inspect_inventory"](request={"as_of_date": "2025-04-01"})
    before = len(repo.calls)
    assert json.loads(inventory["inspect_inventory"](request={"as_of_date": "2025-04-01"}))["error_code"] == "TOOL_LIMIT"
    assert len(repo.calls) == before


@pytest.mark.parametrize("roles,confirmation", [((), True), (("sales_operator",), True),
    (("manager", "sales_operator"), False), (("manager", "sales_operator"), 1)])
def test_confirmed_write_requires_all_roles_and_literal_true(backend, roles, confirmation):
    path, _, service = backend
    action = ConfirmedHelperAction(batch(), "synthetic", roles, confirmation)
    with pytest.raises(HelperError):
        service.commit(action)
    assert counts(path) == (19, 0, 18)


@pytest.mark.parametrize("line,code", [
    (dict(item_name="A4 paper", transaction_type="sales", quantity=1000000, price="1.00"), "INSUFFICIENT_STOCK"),
    (dict(item_name="A4 paper", transaction_type="stock_orders", quantity=1, price="50000.00"), "INSUFFICIENT_CASH"),
    (dict(item_name="Unknown item", transaction_type="sales", quantity=1, price="1.00"), "UNKNOWN_ITEM"),
])
def test_invalid_mutations_leave_no_receipts_or_stock_changes(backend, line, code):
    path, _, service = backend
    with pytest.raises(HelperError, match=code):
        service.commit(confirmed(batch(lines=[line])))
    assert counts(path) == (19, 0, 18)


def test_history_uses_all_terms_and_sentinel_is_not_a_price(backend):
    _, _, service = backend
    result = service.read("retrieve_quote_context", {"search_terms": ["Error"], "limit": 20}).data
    assert any(row["total_amount"] is None and row["price_available"] is False for row in result["quotes"])
    assert result["matching"] == "ALL_TERMS" and result["context_only"] is True
    empty = service.read("retrieve_quote_context", {"search_terms": ["paper", "NO_MATCH_TOKEN"], "limit": 2})
    assert not empty.data["quotes"]


def test_two_stores_have_no_global_binding_leak(template, tmp_path):
    first, second = tmp_path / "first.db", tmp_path / "second.db"
    shutil.copy2(template, first); shutil.copy2(template, second)
    a, b = SqlAlchemyHelperRepository(first), SqlAlchemyHelperRepository(second)
    try:
        sa, sb = HelperService(a), HelperService(b)
        sa.commit(confirmed(batch()))
        with ThreadPoolExecutor(max_workers=2) as pool:
            fa = pool.submit(sa.read, "inspect_cash", {"as_of_date": "2025-04-01"})
            fb = pool.submit(sb.read, "inspect_cash", {"as_of_date": "2025-04-01"})
            assert fa.result().data["cash_balance"] == "45059.10"
            assert fb.result().data["cash_balance"] == "45059.70"
        assert a._globals is not b._globals
        assert a._globals["db_engine"] is b._globals["db_engine"] is None
    finally:
        a.close(); b.close()


def test_read_tools_do_not_change_database_and_source_files(backend):
    path, _, service = backend
    original = hashlib.sha256(path.read_bytes()).hexdigest()
    source = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in DEFAULT_SOURCE.iterdir() if p.is_file()}
    service.read("reconcile_finances", {"as_of_date": "2025-04-01"})
    service.read("retrieve_quote_context", {"search_terms": ["paper"]})
    assert hashlib.sha256(path.read_bytes()).hexdigest() == original
    assert source == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in DEFAULT_SOURCE.iterdir() if p.is_file()}
    assert not (Path.cwd() / "munder_difflin.db").exists()


def test_money_and_mutation_contract_rejects_nonfinite_float_or_code():
    from pydantic import ValidationError
    for price in [float("nan"), "NaN", "-1.00", "0.00", 1.5, "1.001"]:
        with pytest.raises(ValidationError):
            batch(lines=[dict(item_name="A4 paper", transaction_type="sales", quantity=1, price=price)])
    with pytest.raises(ValidationError):
        batch(lines=[dict(item_name="A4 paper", transaction_type="DROP TABLE transactions", quantity=1, price="1.00")])
    assert normalize_cutoff("2025-04-01T02:00:00+02:00") == "2025-04-01T00:00:00.000000"


def test_receipt_failure_rolls_back_helper_writes(backend):
    path, _, service = backend
    with contextlib.closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TRIGGER receipt_failure BEFORE INSERT ON action_receipts "
                           "BEGIN SELECT RAISE(ABORT, 'PRIVATE-RECEIPT-MARKER'); END")
    with pytest.raises(HelperError, match="HELPER_EXECUTION_FAILED"):
        service.commit(confirmed(batch()))
    assert counts(path) == (19, 0, 18)


def test_helper_wrong_id_rolls_back_real_insert(backend):
    path, repo, service = backend
    original = repo._original["create_transaction"]
    def wrong_id(*args):
        return original(*args) + 100
    repo._original["create_transaction"] = wrong_id
    with pytest.raises(HelperError, match="TRANSACTION_ID_MISMATCH"):
        service.commit(confirmed(batch()))
    assert counts(path) == (19, 0, 18)


def test_rejected_schema_upgrade_is_atomic(template, tmp_path):
    path = tmp_path / "conflict.db"
    shutil.copy2(template, path)
    with contextlib.closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE action_receipts (important TEXT)")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(HelperError, match="ADAPTER_SCHEMA_CONFLICT"):
        SqlAlchemyHelperRepository(path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_busy_helper_store_is_safe(backend):
    from beavers_choice.workflow.locking import workflow_lock
    path, repo, service = backend
    with workflow_lock(Path(str(path) + ".helpers.lock")):
        with pytest.raises(HelperError, match="HELPER_STORE_BUSY"):
            service.read("inspect_cash", {"as_of_date": "2025-04-01"})
    assert not repo.calls


def test_backdated_new_action_rejected_but_saved_replay_allowed(backend):
    path, _, service = backend
    request = batch()
    service.commit(confirmed(request))
    with pytest.raises(HelperError, match="NONCHRONOLOGICAL_TRANSACTION"):
        service.commit(confirmed(batch(action_id="BACKDATE", date="2025-03-31")))
    assert service.commit(confirmed(request)).data["request_replayed"] is True
    assert counts(path) == (21, 1, 19)
