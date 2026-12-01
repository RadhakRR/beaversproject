"""Fixed SQL for starter-store identity, seed validation and read-only inspection."""

import contextlib
import sqlite3
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from beavers_choice.domain.models.initialization import InitializationError, InitializationReport

APPLICATION_ID = 0x42564631  # BVF1: distinct from either legacy application database.
TABLES = ("inventory", "transactions", "quotes", "quote_requests", "source_manifest")


class InitializationRepository:
    """Owns all database reads/writes for initialization, outside LLM tools."""

    def __init__(self, path: Path):
        self.path = path.resolve()

    def _read(self):
        connection = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=5)
        connection.execute("PRAGMA query_only=ON")
        return connection

    @staticmethod
    def _check(connection):
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise InitializationError("STORE_INTEGRITY_FAILED")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise InitializationError("STORE_FOREIGN_KEYS_FAILED")

    @staticmethod
    def _counts(connection):
        # Names are internal constants, never user-provided SQL identifiers.
        return {name: connection.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                for name in TABLES}

    def initial_evidence(self, catalog: list[dict], expected_requests: int,
                         expected_quotes: int, expected_stock: list[dict]) -> dict:
        """Verify the supplied initializer really produced the reviewed source seed."""
        with contextlib.closing(self._read()) as connection:
            self._check(connection)
            actual = {name for name, in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if actual != set(TABLES) - {"source_manifest"}:
                raise InitializationError("INITIAL_SCHEMA_MISMATCH")
            inventory = connection.execute(
                "SELECT item_name, category, unit_price, current_stock, min_stock_level FROM inventory"
            ).fetchall()
            observed = {r[0]: (r[1], Decimal(str(r[2])), int(r[3]), int(r[4])) for r in inventory}
            expected = {r["item_name"]: (r["category"], Decimal(str(r["unit_price"])),
                                        r["current_stock"], r["min_stock_level"]) for r in expected_stock}
            if observed != expected or len(observed) != len(inventory):
                raise InitializationError("INITIAL_INVENTORY_MISMATCH")
            rows = connection.execute(
                "SELECT item_name, transaction_type, units, price, transaction_date FROM transactions"
            ).fetchall()
            funding = [r for r in rows if r[0] is None]
            if len(funding) != 1 or funding[0][1:4] != ("sales", None, 50000.0):
                raise InitializationError("INITIAL_FUNDING_MISMATCH")
            purchases = [r for r in rows if r[0] is not None]
            if len(purchases) != len(expected):
                raise InitializationError("INITIAL_TRANSACTIONS_MISMATCH")
            seen = set()
            for item, kind, quantity, price, date in purchases:
                if item not in expected or item in seen or kind != "stock_orders":
                    raise InitializationError("INITIAL_TRANSACTIONS_MISMATCH")
                seen.add(item)
                _, unit_price, stock, _ = expected[item]
                if quantity != stock or abs(Decimal(str(price)) - unit_price * stock) > Decimal("0.000001"):
                    raise InitializationError("INITIAL_TRANSACTIONS_MISMATCH")
            if any(r[4] != "2025-01-01T00:00:00" for r in rows):
                raise InitializationError("INITIAL_DATE_MISMATCH")
            counts = {name: connection.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
                      for name in TABLES[:-1]}
            if counts["quote_requests"] != expected_requests or counts["quotes"] != expected_quotes:
                raise InitializationError("INITIAL_HISTORY_MISMATCH")
            unpriced = connection.execute("SELECT count(*) FROM quotes WHERE total_amount = -1").fetchone()[0]
            value = sum((values[1] * values[2] for values in expected.values()), Decimal(0))
            value = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            return dict(initial_funding=Decimal("50000.00"), initial_inventory_value=value,
                        initial_cash_balance=Decimal("50000.00") - value,
                        catalog_items=len(catalog), stocked_items=len(inventory),
                        historical_requests=expected_requests, historical_quotes=expected_quotes,
                        historical_unpriced_quotes=unpriced,
                        warnings=("Historical -1 amounts are unavailable-price sentinels, not quotation prices.",),
                        table_rows=counts | {"source_manifest": 1})

    def seal(self, report: InitializationReport) -> None:
        """Seal only the newly initialized staging database, never a reopened store."""
        with contextlib.closing(sqlite3.connect(self.path)) as connection:
            with connection:
                connection.execute("""CREATE TABLE source_manifest (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    schema_version INTEGER NOT NULL CHECK(schema_version = 1),
                    report_json TEXT NOT NULL)""")
                connection.execute("INSERT INTO source_manifest VALUES (1, 1, ?)",
                                   (report.model_dump_json(),))
                connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
                connection.execute("PRAGMA user_version=1")

    def inspect(self) -> InitializationReport:
        """Read-only reopen: validate identity/version without reseeding business rows."""
        try:
            with contextlib.closing(self._read()) as connection:
                if connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
                    raise InitializationError("UNRECOGNIZED_STORE")
                if connection.execute("PRAGMA user_version").fetchone()[0] != 1:
                    raise InitializationError("STORE_VERSION_UNSUPPORTED")
                self._check(connection)
                row = connection.execute(
                    "SELECT schema_version, report_json FROM source_manifest WHERE singleton=1"
                ).fetchone()
                if row is None or row[0] != 1:
                    raise InitializationError("STORE_MANIFEST_INVALID")
                report = InitializationReport.model_validate_json(row[1])
                return report.model_copy(update={"status": "REOPENED", "table_rows": self._counts(connection)})
        except InitializationError:
            raise
        except (sqlite3.Error, ValueError, TypeError, KeyError):
            raise InitializationError("STORE_MANIFEST_INVALID") from None
