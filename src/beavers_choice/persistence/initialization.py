"""Opt-in, no-overwrite initialization of isolated starter persistence."""

import argparse
import ast
import csv
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import io
import json
import os
import sqlite3
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy.engine import make_url

from beavers_choice.config import Settings
from beavers_choice.domain.models.initialization import (
    InitializationError, InitializationReport, SourceFingerprint,
)
from beavers_choice.persistence.repositories.initialization import InitializationRepository
from beavers_choice.workflow.locking import workflow_lock
from beavers_choice.workflow.states import WorkflowError

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SOURCE = ROOT / "projectstarter"
DEFAULT_DATABASE = ROOT / "data/fulfillment/operations.db"
FILES = ("project_starter.py", "quote_requests.csv", "quotes.csv", "quote_requests_sample.csv")


def _sources(source: Path):
    """Snapshot and validate source bytes without importing the supplied script."""
    try:
        payloads = {name: (source / name).read_bytes() for name in FILES}
        if any(not content for content in payloads.values()):
            raise ValueError("Empty source")
        tree = ast.parse(payloads["project_starter.py"].decode("utf-8-sig"))
        assignments = [n for n in tree.body if isinstance(n, ast.Assign) and
                       any(isinstance(t, ast.Name) and t.id == "paper_supplies" for t in n.targets)]
        catalog = ast.literal_eval(assignments[0].value)
        if not catalog or len({r["item_name"] for r in catalog}) != len(catalog):
            raise ValueError("Invalid catalog")
        for row in catalog:
            price = Decimal(str(row["unit_price"]))
            if not price.is_finite() or price <= 0 or not row["category"] or not row["item_name"]:
                raise ValueError("Invalid catalog item")
        expected = {
            "quote_requests.csv": {"mood", "job", "need_size", "event", "response"},
            "quotes.csv": {"total_amount", "quote_explanation", "request_metadata"},
            "quote_requests_sample.csv": {"job", "need_size", "event", "request", "request_date"},
        }
        parsed = {}
        for name, columns in expected.items():
            reader = csv.DictReader(io.StringIO(payloads[name].decode("utf-8-sig")))
            if set(reader.fieldnames or ()) != columns or len(reader.fieldnames or ()) != len(columns):
                raise ValueError("Invalid columns")
            parsed[name] = list(reader)
            if not parsed[name] or any(set(r) != columns or any(v is None or not v.strip() for v in r.values())
                                       for r in parsed[name]):
                raise ValueError("Invalid row")
        if len(parsed["quote_requests.csv"]) != len(parsed["quotes.csv"]):
            raise ValueError("Unpaired history")
        if len(parsed["quote_requests_sample.csv"]) != 20:
            raise ValueError("Expected 20 official requests")
        for row in parsed["quote_requests_sample.csv"]:
            datetime.strptime(row["request_date"], "%m/%d/%y")
        for row in parsed["quotes.csv"]:
            metadata = ast.literal_eval(row["request_metadata"])
            amount = Decimal(row["total_amount"])
            # Five supplied historical records use -1 as an outcome sentinel,
            # not a price. Preserve them as history; never treat them as sell prices.
            if not isinstance(metadata, dict) or not amount.is_finite() or (amount < 0 and amount != -1):
                raise ValueError("Invalid history")
        sources = tuple(SourceFingerprint(filename=name, sha256=hashlib.sha256(payloads[name]).hexdigest(),
                                          bytes=len(payloads[name]), rows=len(parsed[name]) if name in parsed else None)
                        for name in FILES)
        return payloads, sources, catalog
    except (OSError, ValueError, SyntaxError, TypeError, KeyError, IndexError, ArithmeticError):
        raise InitializationError("SOURCE_INVALID") from None


def _protect_target(target: Path, source: Path):
    """Protect both default and configured legacy stores, including path aliases."""
    try:
        settings = Settings()
        protected = [ROOT / "data/beavers.db", ROOT / "data/workflows.db", ROOT / "data/demo.db"]
        for url in (settings.database_url, settings.workflow_db_url):
            parsed = make_url(url)
            if parsed.database and parsed.database != ":memory:":
                protected.append(Path(parsed.database).resolve())
        if (target.suffix.lower() not in {".db", ".sqlite", ".sqlite3"} or
                target.is_relative_to(source) or target.is_symlink()):
            raise InitializationError("TARGET_NOT_ISOLATED")
        for path in protected:
            if target == path.resolve() or (target.exists() and path.exists() and os.path.samefile(target, path)):
                raise InitializationError("TARGET_NOT_ISOLATED")
    except InitializationError:
        raise
    except (OSError, ValueError):
        raise InitializationError("TARGET_CONFIGURATION_INVALID") from None


def _expected_stock(catalog: list[dict], seed: int):
    # Local RNG mirrors the reviewed starter initializer, without mutating the
    # parent application's NumPy random state or importing the starter module.
    import numpy as np
    rng = np.random.RandomState(seed)
    result = []
    for index in rng.choice(range(len(catalog)), size=int(len(catalog) * 0.4), replace=False):
        result.append(catalog[index] | {"current_stock": int(rng.randint(200, 800)),
                                       "min_stock_level": int(rng.randint(50, 150))})
    return result


def initialize_store(database: Path = DEFAULT_DATABASE, *, source: Path = DEFAULT_SOURCE,
                     seed: int = 137) -> InitializationReport:
    """Create a fresh store or validate/reopen it; never reset or replace a file."""
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2**32 - 1:
        raise InitializationError("SEED_INVALID")
    database, source = Path(database), Path(source).resolve()
    if database.is_symlink():
        raise InitializationError("TARGET_NOT_ISOLATED")
    database = database.resolve()
    _protect_target(database, source)
    payloads, sources, catalog = _sources(source)
    try:
        database.parent.mkdir(parents=True, exist_ok=True)
        with workflow_lock(Path(str(database) + ".init.lock")):
            if database.exists():
                report = InitializationRepository(database).inspect()
                if report.seed != seed:
                    raise InitializationError("SEED_MISMATCH")
                if report.sources != sources:
                    raise InitializationError("SOURCE_MISMATCH")
                return report
            # Same parent means hard-link publication stays on one filesystem.
            # Only this private stage can be touched by the replace-based starter.
            with TemporaryDirectory(prefix=".initializing-", dir=database.parent) as directory:
                staging = Path(directory)
                for name, content in payloads.items():
                    (staging / name).write_bytes(content)
                temporary_db = staging / "staging.db"
                environment = os.environ.copy()
                for key in ("OPENAI_API_KEY", "UDACITY_OPENAI_API_KEY", "DATABASE_URL", "WORKFLOW_DB_URL"):
                    environment.pop(key, None)
                environment.update(LLM_ENABLED="false", PYTHONDONTWRITEBYTECODE="1")
                process = subprocess.run(
                    [sys.executable, "-I", "-B", "-m", "beavers_choice.persistence.initialization_worker",
                     "--database", str(temporary_db), "--seed", str(seed)],
                    cwd=staging, env=environment, capture_output=True, timeout=60,
                )
                if process.returncode != 0 or not temporary_db.is_file():
                    raise InitializationError("INITIALIZATION_FAILED")
                repository = InitializationRepository(temporary_db)
                evidence = repository.initial_evidence(catalog,
                    next(r.rows for r in sources if r.filename == "quote_requests.csv"),
                    next(r.rows for r in sources if r.filename == "quotes.csv"), _expected_stock(catalog, seed))
                report = InitializationReport(status="CREATED", seed=seed, store_id=uuid4().hex,
                    initialized_at=datetime.now(timezone.utc).isoformat(), sources=sources,
                    evaluation_requests=20, **evidence)
                repository.seal(report)
                repository.inspect()  # Verify the sealed store before publishing it.
                if _sources(source)[1] != sources:
                    raise InitializationError("SOURCE_CHANGED_DURING_INITIALIZATION")
                # Atomic, no-replace publication. Unsupported filesystems fail safely.
                os.link(temporary_db, database)
                return report
    except InitializationError:
        raise
    except WorkflowError:
        raise InitializationError("INITIALIZATION_BUSY") from None
    except subprocess.TimeoutExpired:
        raise InitializationError("INITIALIZATION_TIMEOUT") from None
    except FileExistsError:
        raise InitializationError("TARGET_ALREADY_EXISTS") from None
    except (OSError, ValueError, sqlite3.Error):
        raise InitializationError("INITIALIZATION_FAILED") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--seed", type=int, default=137)
    args = parser.parse_args(argv)
    try:
        print(initialize_store(args.database, source=args.source, seed=args.seed).model_dump_json(indent=2))
        return 0
    except InitializationError as error:
        print(json.dumps({"status": "FAILED", "error_code": error.code}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
