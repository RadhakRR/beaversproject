"""Isolated immutable requests/quote revisions; no inventory or cash posting."""

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json

from beavers_choice.domain.models.helper_operations import HelperError
from beavers_choice.domain.models.quotations import QuotationAssessment, QuotationError
from beavers_choice.persistence.repositories.helper_operations import SqlAlchemyHelperRepository


def request_fingerprint(request):
    return hashlib.sha256(json.dumps(request.model_dump(mode="json"), sort_keys=True,
                                      separators=(",", ":")).encode()).hexdigest()


class SqlAlchemyQuotationRepository:
    def __init__(self, helpers: SqlAlchemyHelperRepository):
        self.helpers = helpers
        with self.unit_of_work() as session:
            c = session.connection
            columns = {r[1] for r in c.exec_driver_sql("PRAGMA table_info(source_manifest)")}
            if "quotation_schema_version" not in columns:
                c.exec_driver_sql("ALTER TABLE source_manifest ADD COLUMN quotation_schema_version INTEGER NOT NULL DEFAULT 1")
            if c.exec_driver_sql("SELECT quotation_schema_version FROM source_manifest").scalar_one() != 1:
                raise QuotationError("QUOTATION_SCHEMA_CONFLICT")
            c.exec_driver_sql("""CREATE TABLE IF NOT EXISTS runs (
                run_id TEXT PRIMARY KEY, source_sha256 TEXT NOT NULL, created_at TEXT NOT NULL)""")
            c.exec_driver_sql("""CREATE TABLE IF NOT EXISTS requests (
                run_id TEXT NOT NULL REFERENCES runs(run_id), request_id TEXT NOT NULL,
                source_row INTEGER NOT NULL, fingerprint TEXT NOT NULL, request_json TEXT NOT NULL,
                PRIMARY KEY(run_id, request_id), UNIQUE(run_id, source_row))""")
            c.exec_driver_sql("""CREATE TABLE IF NOT EXISTS quotations (
                run_id TEXT NOT NULL, request_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>0),
                quote_id TEXT NOT NULL, assessment_json TEXT NOT NULL,
                PRIMARY KEY(run_id, request_id, revision), UNIQUE(quote_id, revision),
                FOREIGN KEY(run_id,request_id) REFERENCES requests(run_id,request_id))""")
            for table, expected in {
                "runs": {"run_id", "source_sha256", "created_at"},
                "requests": {"run_id", "request_id", "source_row", "fingerprint", "request_json"},
                "quotations": {"run_id", "request_id", "revision", "quote_id", "assessment_json"},
            }.items():
                if {r[1] for r in c.exec_driver_sql(f"PRAGMA table_info({table})")} != expected:
                    raise QuotationError("QUOTATION_SCHEMA_CONFLICT")
            for table, primary in {"runs": ("run_id",), "requests": ("run_id", "request_id"),
                                   "quotations": ("run_id", "request_id", "revision")}.items():
                columns = list(c.exec_driver_sql(f"PRAGMA table_info({table})"))
                actual = tuple(r[1] for r in sorted(columns, key=lambda r: r[5]) if r[5])
                if actual != primary:
                    raise QuotationError("QUOTATION_SCHEMA_CONFLICT")
            for table, expected in {"requests": ("run_id", "source_row"),
                                    "quotations": ("quote_id", "revision")}.items():
                unique = set()
                for index in c.exec_driver_sql(f"PRAGMA index_list({table})").fetchall():
                    if index[2]:
                        escaped = index[1].replace('"', '""')
                        unique.add(tuple(r[2] for r in c.exec_driver_sql(f'PRAGMA index_info("{escaped}")')))
                if expected not in unique:
                    raise QuotationError("QUOTATION_SCHEMA_CONFLICT")
            if not list(c.exec_driver_sql("PRAGMA foreign_key_list(requests)")) or len(list(c.exec_driver_sql("PRAGMA foreign_key_list(quotations)"))) != 2:
                raise QuotationError("QUOTATION_SCHEMA_CONFLICT")

    @property
    def catalog(self):
        return tuple(dict(row) for row in self.helpers._catalog.values())

    @contextmanager
    def unit_of_work(self):
        try:
            with self.helpers._session() as connection:
                yield _QuotationSession(connection, self.helpers)
        except QuotationError:
            raise
        except HelperError:
            raise QuotationError("QUOTATION_EVIDENCE_UNAVAILABLE") from None


class _QuotationSession:
    def __init__(self, connection, helpers):
        self.connection, self.helpers = connection, helpers

    def counts(self):
        return {name: self.connection.exec_driver_sql(f"SELECT count(*) FROM {name}").scalar_one()
                for name in ("transactions", "inventory", "action_receipts", "runs", "requests", "quotations")}

    def has_order(self, request):
        exists = self.connection.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE type='table' AND name='orders'").fetchone()
        return bool(exists and self.connection.exec_driver_sql(
            "SELECT 1 FROM orders WHERE run_id=? AND request_id=?",(request.run_id,request.request_id)).fetchone())

    def latest(self, request):
        run = self.connection.exec_driver_sql("SELECT source_sha256 FROM runs WHERE run_id=?", (request.run_id,)).fetchone()
        if run and run[0] != request.source_sha256:
            raise QuotationError("RUN_SOURCE_CONFLICT")
        row = self.connection.exec_driver_sql(
            "SELECT fingerprint FROM requests WHERE run_id=? AND request_id=?", (request.run_id, request.request_id)).fetchone()
        if row and row[0] != request_fingerprint(request):
            raise QuotationError("REQUEST_ID_CONFLICT")
        other = self.connection.exec_driver_sql(
            "SELECT request_id FROM requests WHERE run_id=? AND source_row=?", (request.run_id, request.source_row)).fetchone()
        if other and other[0] != request.request_id:
            raise QuotationError("SOURCE_ROW_CONFLICT")
        saved = self.connection.exec_driver_sql("""SELECT assessment_json FROM quotations
            WHERE run_id=? AND request_id=? ORDER BY revision DESC LIMIT 1""", (request.run_id, request.request_id)).fetchone()
        return QuotationAssessment.model_validate_json(saved[0]) if saved else None

    def snapshot(self, cutoff, quantities):
        h = self.helpers
        positive = h._call("get_all_inventory", cutoff)
        cash, stocks = h._ledger(self.connection, cutoff)
        if {k: int(v) for k, v in positive.items()} != {k: v for k, v in stocks.items() if v > 0}:
            raise QuotationError("STOCK_EVIDENCE_UNAVAILABLE")
        observed_cash = h._cash(self.connection, cutoff)
        controls = h._controls(self.connection)
        physical = dict(stocks)
        stocks = {item: quantity - controls["held"].get(item, 0) for item, quantity in stocks.items()}
        if any(q < 0 for q in stocks.values()) or Decimal(observed_cash) < controls["encumbered"]:
            raise QuotationError("OWNERSHIP_EVIDENCE_INVALID")
        observed_cash = str(Decimal(observed_cash) - controls["encumbered"])
        if any(due <= cutoff[:10] for due in controls["due"]):
            raise QuotationError("DUE_SETTLEMENTS_REQUIRED")
        available, arrivals = {}, {}
        for item, quantity in quantities.items():
            frame = h._call("get_stock_level", item, cutoff)
            if frame["current_stock"].iloc[0] != physical.get(item, 0):
                raise QuotationError("STOCK_EVIDENCE_UNAVAILABLE")
            available[item] = stocks.get(item, 0)
            short = max(quantity - available[item], 0)
            arrivals[item] = h._call("get_supplier_delivery_date", cutoff[:10], short) if short else cutoff[:10]
        ledger = [list(r) for r in self.connection.exec_driver_sql(
            "SELECT rowid,item_name,transaction_type,units,price,transaction_date FROM transactions ORDER BY rowid")]
        ledger_hash = hashlib.sha256(json.dumps(ledger, separators=(",", ":")).encode()).hexdigest()
        if controls["version"]:
            ledger_hash = hashlib.sha256(json.dumps({"ledger": ledger_hash,
                "ownership_version": controls["version"], "holds": controls["rows"]},
                sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        return {"stock": available, "cash": observed_cash, "arrivals": arrivals,
                "physical_stock": physical, "held": controls["held"],
                "ledger_version": max((r[0] for r in ledger), default=0), "ledger_hash": ledger_hash,
                "business_date": controls["clock"],
                "source_hashes": {r.filename: r.sha256 for r in self._source_records()}}

    def _source_records(self):
        from beavers_choice.domain.models.initialization import InitializationReport
        row = self.connection.exec_driver_sql("SELECT report_json FROM source_manifest WHERE singleton=1").scalar_one()
        return InitializationReport.model_validate_json(row).sources

    def history(self, items):
        if not items:
            return ()
        rows = self.helpers._call("search_quote_history", [items[0]], 5)
        return tuple({**row, "total_amount": str(row["total_amount"]) if Decimal(str(row["total_amount"])) >= 0 else None,
                      "context_only": True} for row in rows)

    def save(self, assessment):
        request = assessment.request
        self.connection.exec_driver_sql("INSERT OR IGNORE INTO runs VALUES (?, ?, ?)",
            (request.run_id, request.source_sha256, datetime.now(timezone.utc).isoformat()))
        self.connection.exec_driver_sql("INSERT OR IGNORE INTO requests VALUES (?, ?, ?, ?, ?)",
            (request.run_id, request.request_id, request.source_row, request_fingerprint(request), request.model_dump_json()))
        self.connection.exec_driver_sql("INSERT INTO quotations VALUES (?, ?, ?, ?, ?)",
            (request.run_id, request.request_id, assessment.quote.revision, assessment.quote.quote_id, assessment.model_dump_json()))
