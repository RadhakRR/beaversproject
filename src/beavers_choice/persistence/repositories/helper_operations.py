"""Actual starter helpers, scoped to one SQLite connection and caller-owned commit."""

from contextlib import contextmanager, nullcontext
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
import runpy
from threading import RLock

from sqlalchemy import MetaData

from beavers_choice.domain.models.helper_operations import (
    HelperBatchRequest, HelperCallRecord, HelperError,
)
from beavers_choice.persistence.database import Database
from beavers_choice.persistence.initialization import DEFAULT_SOURCE, _protect_target, _sources
from beavers_choice.persistence.repositories.initialization import InitializationRepository
from beavers_choice.workflow.locking import workflow_lock
from beavers_choice.workflow.states import WorkflowError

HELPERS = ("create_transaction", "get_all_inventory", "get_stock_level",
           "get_supplier_delivery_date", "get_cash_balance", "generate_financial_report",
           "search_quote_history")
CENT = Decimal("0.01")
IMPORT_LOCK = RLock()


def money(value) -> str:
    result = Decimal(str(value))
    if not result.is_finite():
        raise HelperError("NONFINITE_HELPER_OUTPUT")
    return str(result.quantize(CENT, rounding=ROUND_HALF_UP))


class SqlAlchemyHelperRepository:
    """Trusted source import only; tools cannot select a module, function or SQL."""

    def __init__(self, database: Path, *, source: Path = DEFAULT_SOURCE):
        self.path, self.source = Path(database).resolve(), Path(source).resolve()
        self._mutex, self._records, self._stack = RLock(), [], []
        self._db = None
        try:
            _protect_target(self.path, self.source)
            report = InitializationRepository(self.path).inspect()
            _, fingerprints, catalog = _sources(self.source)
            if report.sources != fingerprints:
                raise HelperError("SOURCE_MISMATCH")
            self._catalog = {row["item_name"]: row for row in catalog}
            with IMPORT_LOCK:
                loaded = runpy.run_path(str(self.source / "project_starter.py"), run_name="_bound_starter_helpers_")
            # runpy returns a copy; functions retain their true global namespace.
            self._original = {name: loaded[name] for name in HELPERS}
            self._globals = self._original["get_cash_balance"].__globals__
            loaded["db_engine"].dispose()  # Lazy default engine was never connected.
            self._globals["db_engine"] = None
            self._globals["print"] = self._quiet_print
            for name in HELPERS:
                self._globals[name] = self._wrapped(name)
            if _sources(self.source)[1] != fingerprints:
                raise HelperError("SOURCE_MISMATCH")
            self._db = Database(f"sqlite:///{self.path.as_posix()}", metadata=MetaData())
            self._ensure_schema()
        except HelperError:
            self.close()
            raise
        except Exception:
            self.close()
            raise HelperError("HELPER_STORE_UNAVAILABLE") from None

    @property
    def catalog_names(self):
        return frozenset(self._catalog)

    @property
    def calls(self):
        return tuple(self._records)

    def close(self):
        if self._db is not None:
            self._db.close()

    def _quiet_print(self, *args, **kwargs):
        # Do not redirect process-global stdout or retain private message values.
        if self._stack:
            self._stack[-1]["printed"] = True

    def _wrapped(self, name):
        def invoke(*args, **kwargs):
            flag = {"printed": False}
            self._stack.append(flag)
            try:
                value = self._original[name](*args, **kwargs)
                # The supplied cash function prints and returns 0 on SQL errors.
                if name == "get_cash_balance" and flag["printed"]:
                    raise HelperError("FINANCIAL_EVIDENCE_UNAVAILABLE")
                self._records.append(HelperCallRecord(helper=name, success=True))
                return value
            except Exception as error:
                code = error.code if isinstance(error, HelperError) else (
                    "FINANCIAL_EVIDENCE_UNAVAILABLE" if name == "get_cash_balance" else "HELPER_EXECUTION_FAILED")
                self._records.append(HelperCallRecord(helper=name, success=False, error_code=code))
                raise HelperError(code) from None
            finally:
                self._stack.pop()
        return invoke

    @contextmanager
    def _session(self):
        """All helper I/O, including nested calls, uses this exact connection."""
        try:
            with self._mutex, workflow_lock(Path(str(self.path) + ".helpers.lock")):
                with self._db.engine.begin() as connection:
                    # pandas recognizes the real SQLAlchemy Connection. The one
                    # engine-style helper also gets a non-closing borrowed scope.
                    connection.connect = lambda: nullcontext(connection)
                    self._globals["db_engine"] = connection
                    try:
                        yield connection
                    finally:
                        self._globals["db_engine"] = None
                        del connection.connect
        except HelperError:
            raise
        except WorkflowError:
            raise HelperError("HELPER_STORE_BUSY") from None
        except Exception:
            raise HelperError("HELPER_EXECUTION_FAILED") from None

    def _ensure_schema(self):
        with self._session() as connection:
            columns = {r[1] for r in connection.exec_driver_sql("PRAGMA table_info(source_manifest)")}
            if "helper_schema_version" not in columns:
                connection.exec_driver_sql(
                    "ALTER TABLE source_manifest ADD COLUMN helper_schema_version INTEGER NOT NULL DEFAULT 1")
            if connection.exec_driver_sql("SELECT helper_schema_version FROM source_manifest").scalar_one() != 1:
                raise HelperError("ADAPTER_SCHEMA_CONFLICT")
            connection.exec_driver_sql("""CREATE TABLE IF NOT EXISTS action_receipts (
                action_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                kind TEXT NOT NULL, result_json TEXT NOT NULL)""")
            expected = {"action_id", "fingerprint", "kind", "result_json"}
            columns = list(connection.exec_driver_sql("PRAGMA table_info(action_receipts)"))
            if ({r[1] for r in columns} != expected or
                    next(r[5] for r in columns if r[1] == "action_id") != 1 or
                    any(not r[3] for r in columns if r[1] != "action_id")):
                raise HelperError("ADAPTER_SCHEMA_CONFLICT")

    def _call(self, name, *args):
        return self._globals[name](*args)

    def _controls(self, connection, *, exclude_order_id=None):
        """Pending ownership is not stock/cash; absent Step 6 schema means no holds."""
        columns = {r[1] for r in connection.exec_driver_sql("PRAGMA table_info(source_manifest)")}
        if "settlement_schema_version" not in columns:
            return dict(held={}, encumbered=Decimal(0), version=0, clock="2025-01-01", due=(), rows=[])
        version, clock = connection.exec_driver_sql(
            "SELECT settlement_version, settlement_date FROM source_manifest").one()
        rows = connection.exec_driver_sql("""SELECT o.order_id,o.due_date,l.line_id,l.item_name,
            l.held_units,l.purchase_cost FROM orders o JOIN order_lines l ON l.order_id=o.order_id
            WHERE o.status IN ('AWAITING_SUPPLY','READY_TO_SETTLE') AND l.status='PENDING'
            AND (? IS NULL OR o.order_id != ?) ORDER BY o.sequence,l.line_id""",
            (exclude_order_id, exclude_order_id)).fetchall()
        held, encumbered = {}, Decimal(0)
        for _, _, _, item, quantity, cost in rows:
            held[item] = held.get(item, 0) + quantity
            encumbered += Decimal(cost)
        return dict(held=held, encumbered=encumbered, version=version, clock=clock,
                    due=tuple({r[1] for r in rows}), rows=[list(r) for r in rows])

    def _ledger(self, connection, cutoff):
        rows = connection.exec_driver_sql(
            "SELECT item_name, transaction_type, units, price FROM transactions WHERE transaction_date <= ?",
            (cutoff,)).fetchall()
        cash, stocks = Decimal(0), {}
        for item, kind, units, price in rows:
            amount = Decimal(str(price))
            if not amount.is_finite() or amount < 0 or kind not in {"stock_orders", "sales"}:
                raise HelperError("LEDGER_INVARIANT_FAILED")
            cash += amount if kind == "sales" else -amount
            if item is not None:
                if item not in self._catalog or units is None or int(units) != units or units <= 0:
                    raise HelperError("LEDGER_INVARIANT_FAILED")
                stocks[item] = stocks.get(item, 0) + int(units) * (1 if kind == "stock_orders" else -1)
        if cash < 0 or any(q < 0 for q in stocks.values()):
            raise HelperError("LEDGER_INVARIANT_FAILED")
        return cash, stocks

    def _cash(self, connection, cutoff):
        actual = self._call("get_cash_balance", cutoff)
        expected, _ = self._ledger(connection, cutoff)
        if money(actual) != money(expected):
            raise HelperError("FINANCIAL_EVIDENCE_UNAVAILABLE")
        return money(expected)

    def inventory(self, cutoff):
        with self._session() as connection:
            actual = self._call("get_all_inventory", cutoff)
            _, expected = self._ledger(connection, cutoff)
            normalized = {str(item): int(quantity) for item, quantity in actual.items()}
            if normalized != {k: v for k, v in expected.items() if v > 0}:
                raise HelperError("STOCK_EVIDENCE_UNAVAILABLE")
            return {"as_of": cutoff, "stock": normalized}

    def stock(self, item, cutoff):
        with self._session() as connection:
            actual = self._call("get_stock_level", item, cutoff)
            _, expected = self._ledger(connection, cutoff)
            value = actual["current_stock"].iloc[0]
            if value != expected.get(item, 0):
                raise HelperError("STOCK_EVIDENCE_UNAVAILABLE")
            return {"item_name": item, "as_of": cutoff, "current_stock": int(value)}

    def delivery(self, date, quantity):
        with self._session():
            value = self._call("get_supplier_delivery_date", date, quantity)
            return {"input_date": date, "quantity": quantity, "available_date": value,
                    "assumption": "Supplied quantity-based estimate; not carrier booking or guaranteed delivery."}

    def history(self, terms, limit):
        with self._session():
            rows = self._call("search_quote_history", terms, limit)
            normalized = []
            for row in rows:
                amount = Decimal(str(row["total_amount"]))
                normalized.append({**row, "total_amount": money(amount) if amount >= 0 else None,
                                   "price_available": amount >= 0})
            return {"context_only": True, "matching": "ALL_TERMS", "quotes": normalized}

    def cash(self, cutoff):
        with self._session() as connection:
            return {"as_of": cutoff, "currency": "SIMULATED_DOLLAR", "cash_balance": self._cash(connection, cutoff)}

    def financial_report(self, cutoff):
        with self._session() as connection:
            return self._financial_report_bound(connection, cutoff)

    def _financial_report_bound(self, connection, cutoff):
        actual = self._call("generate_financial_report", cutoff)
        expected_cash, stocks = self._ledger(connection, cutoff)
        value = sum((Decimal(str(self._catalog[item]["unit_price"])) * quantity
                     for item, quantity in stocks.items()), Decimal(0))
        if (money(actual["cash_balance"]) != money(expected_cash) or
                money(actual["inventory_value"]) != money(value) or
                money(actual["total_assets"]) != money(expected_cash + value)):
            raise HelperError("FINANCIAL_EVIDENCE_UNAVAILABLE")
        products = [{**r, "total_revenue": money(r["total_revenue"])}
                    for r in actual["top_selling_products"] if r["item_name"] is not None]
        return {"as_of": cutoff, "currency": "SIMULATED_DOLLAR", "cash_balance": money(expected_cash),
                "inventory_value": money(value), "total_assets": money(expected_cash + value),
                "inventory_summary": [{**r, "unit_price": str(r["unit_price"]), "value": money(r["value"])}
                                      for r in actual["inventory_summary"]],
                "top_selling_products": products,
                "warnings": ["Initial funding excluded; supplied top-five query may leave fewer than five product rows."]}

    def commit(self, batch: HelperBatchRequest, effective_at: str):
        with self._session() as connection:
            return self._commit_bound(connection, batch, effective_at)

    def _commit_bound(self, connection, batch: HelperBatchRequest, effective_at: str, *, owned_order_id=None):
        fingerprint = hashlib.sha256(json.dumps(
            {"batch": batch.model_dump(mode="json"), "effective_at": effective_at},
            sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        row = connection.exec_driver_sql(
            "SELECT fingerprint, kind, result_json FROM action_receipts WHERE action_id=?", (batch.action_id,)).fetchone()
        if row:
            if row[0] != fingerprint or row[1] != "HELPER_BATCH":
                raise HelperError("HELPER_ACTION_CONFLICT")
            return json.loads(row[2]) | {"request_replayed": True}
        latest = connection.exec_driver_sql("SELECT max(transaction_date) FROM transactions").scalar_one()
        if latest and effective_at < latest:
            raise HelperError("NONCHRONOLOGICAL_TRANSACTION")
        controls = self._controls(connection, exclude_order_id=owned_order_id)
        if effective_at[:10] < controls["clock"]:
            raise HelperError("NONCHRONOLOGICAL_TRANSACTION")
        if owned_order_id is None and any(due <= effective_at[:10] for due in controls["due"]):
            raise HelperError("DUE_SETTLEMENTS_REQUIRED")
        before = self._cash(connection, effective_at)
        _, stocks = self._ledger(connection, effective_at)
        purchases = sum((line.price for line in batch.lines if line.transaction_type == "stock_orders"), Decimal(0))
        if purchases > Decimal(before) - controls["encumbered"]:
            raise HelperError("INSUFFICIENT_CASH")
        # Validate the entire batch before any helper writes; sale proceeds
        # cannot fund the purchase cost that had to be available beforehand.
        available = {item: quantity - controls["held"].get(item, 0) for item, quantity in stocks.items()}
        if any(quantity < 0 for quantity in available.values()):
            raise HelperError("STOCK_HOLD_INVARIANT_FAILED")
        for line in batch.lines:
            if line.item_name not in self._catalog:
                raise HelperError("UNKNOWN_ITEM")
            if line.transaction_type == "stock_orders":
                available[line.item_name] = available.get(line.item_name, 0) + line.quantity
        for line in batch.lines:
            if line.transaction_type == "sales":
                available[line.item_name] = available.get(line.item_name, 0) - line.quantity
                if available[line.item_name] < 0:
                    raise HelperError("INSUFFICIENT_STOCK")
        ids = []
        ordered = sorted(batch.lines, key=lambda line: line.transaction_type != "stock_orders")
        for line in ordered:
            if line.transaction_type == "stock_orders":
                catalog = self._catalog[line.item_name]
                connection.exec_driver_sql("""INSERT INTO inventory
                    (item_name, category, unit_price, current_stock, min_stock_level)
                    SELECT ?, ?, ?, 0, 0 WHERE NOT EXISTS
                    (SELECT 1 FROM inventory WHERE item_name=?)""",
                    (line.item_name, catalog["category"], catalog["unit_price"], line.item_name))
            identifier = self._call("create_transaction", line.item_name, line.transaction_type,
                                    line.quantity, float(line.price), effective_at)
            actual = connection.exec_driver_sql(
                "SELECT rowid, item_name, transaction_type, units, price, transaction_date "
                "FROM transactions ORDER BY rowid DESC LIMIT 1").fetchone()
            if (actual[0] != identifier or actual[1:4] != (line.item_name, line.transaction_type, line.quantity)
                    or money(actual[4]) != money(line.price) or actual[5] != effective_at):
                raise HelperError("TRANSACTION_ID_MISMATCH")
            ids.append(identifier)
        after = self._cash(connection, effective_at)
        sales = sum((line.price for line in batch.lines if line.transaction_type == "sales"), Decimal(0))
        if money(Decimal(before) + sales - purchases) != after:
            raise HelperError("FINANCIAL_EVIDENCE_UNAVAILABLE")
        result = {"action_id": batch.action_id, "transaction_ids": ids, "cash_before": before,
                  "cash_after": after, "cash_delta": money(Decimal(after) - Decimal(before)),
                  "request_replayed": False, "scope": "AUTHORIZED_HELPER_BATCH_NOT_CUSTOMER_FULFILLMENT"}
        connection.exec_driver_sql("INSERT INTO action_receipts VALUES (?, ?, 'HELPER_BATCH', ?)",
                                  (batch.action_id, fingerprint, json.dumps(result)))
        return result
