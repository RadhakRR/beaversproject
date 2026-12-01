"""Real starter bootstrap in disposable stores; legacy state never participates."""

import contextlib
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

from beavers_choice.domain.models.initialization import InitializationError
from beavers_choice.persistence.initialization import (
    DEFAULT_SOURCE, ROOT, initialize_store, main,
)
from beavers_choice.workflow.locking import workflow_lock


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def source(tmp_path):
    folder = tmp_path / "source"
    folder.mkdir()
    for name in ("project_starter.py", "quote_requests.csv", "quotes.csv", "quote_requests_sample.csv"):
        shutil.copy2(DEFAULT_SOURCE / name, folder / name)
    return folder


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    path = tmp_path_factory.mktemp("starter-baseline") / "operations.db"
    report = initialize_store(path)
    return path, report


def test_actual_starter_seed_and_reopen_are_read_only(seeded):
    path, first = seeded
    before = digest(path)
    report = initialize_store(path)
    assert first.status == "CREATED" and report.status == "REOPENED"
    assert report.store_id == first.store_id and digest(path) == before
    assert str(report.initial_cash_balance) == "45059.70"
    assert str(report.initial_inventory_value) == "4940.30"
    assert str(report.initial_funding) == "50000.00"
    assert report.catalog_items == 46 and report.stocked_items == 18
    assert report.historical_requests == report.historical_quotes == 100
    assert report.historical_unpriced_quotes == 5
    assert report.evaluation_requests == 20
    assert report.table_rows == dict(inventory=18, transactions=19, quotes=100,
                                     quote_requests=100, source_manifest=1)
    assert len(report.sources) == 4


def test_independent_stores_have_deterministic_seed_data(seeded, tmp_path):
    path, original = seeded
    other = tmp_path / "other.db"
    report = initialize_store(other)
    assert report.store_id != original.store_id
    assert report.sources == original.sources
    assert report.initial_cash_balance == original.initial_cash_balance
    with contextlib.closing(sqlite3.connect(path)) as a, contextlib.closing(sqlite3.connect(other)) as b:
        assert a.execute("SELECT * FROM inventory ORDER BY item_name").fetchall() == b.execute(
            "SELECT * FROM inventory ORDER BY item_name").fetchall()


def test_reopen_preserves_later_ledger_rows(tmp_path):
    path = tmp_path / "mutated.db"
    first = initialize_store(path)
    with contextlib.closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute("INSERT INTO transactions(item_name, transaction_type, units, price, transaction_date) "
                               "VALUES ('A4 paper', 'sales', 1, 1, '2025-04-01T00:00:00')")
    before = digest(path)
    report = initialize_store(path)
    assert report.store_id == first.store_id
    assert report.table_rows["transactions"] == 20 and digest(path) == before
    assert report.initial_cash_balance == first.initial_cash_balance


@pytest.mark.parametrize("seed", [-1, 2**32, True, "137"])
def test_invalid_seed_never_creates_database(seed, tmp_path):
    target = tmp_path / "invalid.db"
    with pytest.raises(InitializationError, match="SEED_INVALID"):
        initialize_store(target, seed=seed)
    assert not target.exists()


def test_different_seed_reopen_rejected_without_changes(seeded):
    path, _ = seeded
    before = digest(path)
    with pytest.raises(InitializationError, match="SEED_MISMATCH"):
        initialize_store(path, seed=138)
    assert digest(path) == before


def test_changed_sources_cannot_silently_reseed(seeded, source):
    path, _ = seeded
    before = digest(path)
    with (source / "project_starter.py").open("a", encoding="utf-8") as handle:
        handle.write("\n# reviewed-source identity changed\n")
    with pytest.raises(InitializationError, match="SOURCE_MISMATCH"):
        initialize_store(path, source=source)
    assert digest(path) == before


@pytest.mark.parametrize("kind", ["empty", "unrelated_sqlite", "non_database"])
def test_unknown_existing_files_never_replaced(kind, tmp_path):
    path = tmp_path / "existing.db"
    if kind == "empty":
        path.touch()
    elif kind == "non_database":
        path.write_bytes(b"unrelated file must survive")
    else:
        with contextlib.closing(sqlite3.connect(path)) as connection:
            connection.execute("CREATE TABLE important(value TEXT)")
    before = digest(path)
    with pytest.raises(InitializationError):
        initialize_store(path)
    assert digest(path) == before


@pytest.mark.parametrize("filename", ["beavers.db", "workflows.db", "demo.db"])
def test_default_legacy_targets_rejected_before_open(filename):
    path = ROOT / "data" / filename
    before = digest(path) if path.exists() else None
    with pytest.raises(InitializationError, match="TARGET_NOT_ISOLATED"):
        initialize_store(path)
    assert (digest(path) if path.exists() else None) == before


def test_configured_legacy_database_protected_even_if_absent(tmp_path, monkeypatch):
    path = tmp_path / "configured.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{path.as_posix()}")
    with pytest.raises(InitializationError, match="TARGET_NOT_ISOLATED"):
        initialize_store(path)
    assert not path.exists()


def test_hardlink_alias_of_legacy_database_rejected(tmp_path, monkeypatch):
    path = tmp_path / "protected.db"
    path.write_bytes(b"legacy sentinel")
    alias = tmp_path / "alias.db"
    alias.hardlink_to(path)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{path.as_posix()}")
    with pytest.raises(InitializationError, match="TARGET_NOT_ISOLATED"):
        initialize_store(alias)
    assert path.read_bytes() == alias.read_bytes() == b"legacy sentinel"


def test_source_directory_is_never_a_database_destination(source):
    path = source / "operations.db"
    with pytest.raises(InitializationError, match="TARGET_NOT_ISOLATED"):
        initialize_store(path, source=source)
    assert not path.exists()


@pytest.mark.parametrize("damage", ["missing", "date", "count", "metadata"])
def test_bad_source_rejected_without_publishing(source, tmp_path, damage):
    path = tmp_path / "bad.db"
    sample = source / "quote_requests_sample.csv"
    if damage == "missing":
        sample.unlink()
    elif damage == "date":
        sample.write_text(sample.read_text().replace("04/01/25", "99/99/25"))
    elif damage == "count":
        import csv
        with sample.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle); fields = reader.fieldnames; rows = list(reader)
        with sample.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields); writer.writeheader(); writer.writerows(rows[:-1])
    else:
        import csv
        quotes = source / "quotes.csv"
        with quotes.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle); fields = reader.fieldnames; rows = list(reader)
        rows[0]["request_metadata"] = "invalid"
        with quotes.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields); writer.writeheader(); writer.writerows(rows)
    with pytest.raises(InitializationError, match="SOURCE_INVALID"):
        initialize_store(path, source=source)
    assert not path.exists()


def test_child_failure_is_sanitized_and_atomic(source, tmp_path, capsys):
    path = tmp_path / "failed.db"
    # The real supplied initializer creates tables first, then fails. A private
    # staging file may be partial; the requested destination must stay absent.
    with (source / "project_starter.py").open("a", encoding="utf-8") as handle:
        handle.write("\ndef init_database(db_engine, seed=137):\n"
                     "    import pandas as pd\n"
                     "    pd.DataFrame({'private': ['PRIVATE-FAILURE-MARKER']}).to_sql('partial', db_engine)\n"
                     "    raise RuntimeError('PRIVATE-FAILURE-MARKER')\n")
    assert main(["--database", str(path), "--source", str(source)]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["error_code"] == "INITIALIZATION_FAILED"
    assert "PRIVATE-FAILURE-MARKER" not in output.out + output.err
    assert not path.exists() and not list(tmp_path.glob(".initializing-*"))


def test_timeout_cleans_staging_without_publishing(tmp_path, monkeypatch):
    path = tmp_path / "timeout.db"
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("starter", 60)
    monkeypatch.setattr("beavers_choice.persistence.initialization.subprocess.run", timeout)
    with pytest.raises(InitializationError, match="INITIALIZATION_TIMEOUT"):
        initialize_store(path)
    assert not path.exists() and not list(tmp_path.glob(".initializing-*"))


def test_concurrent_initializer_is_busy(tmp_path):
    path = tmp_path / "busy.db"
    with workflow_lock(Path(str(path) + ".init.lock")):
        with pytest.raises(InitializationError, match="INITIALIZATION_BUSY"):
            initialize_store(path)
    assert not path.exists()


def test_publish_race_preserves_other_file(tmp_path, monkeypatch):
    path = tmp_path / "race.db"
    def occupied(source, destination):
        destination.write_bytes(b"another writer won")
        raise FileExistsError()
    monkeypatch.setattr("beavers_choice.persistence.initialization.os.link", occupied)
    with pytest.raises(InitializationError, match="TARGET_ALREADY_EXISTS"):
        initialize_store(path)
    assert path.read_bytes() == b"another writer won"


def test_version_mismatch_does_not_reset(tmp_path, seeded):
    path = tmp_path / "future.db"
    shutil.copy2(seeded[0], path)
    with contextlib.closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA user_version=2")
    before = digest(path)
    with pytest.raises(InitializationError, match="STORE_VERSION_UNSUPPORTED"):
        initialize_store(path)
    assert digest(path) == before


def test_initializer_does_not_change_cwd_sources_or_numpy_rng(tmp_path):
    import numpy as np
    cwd = Path.cwd()
    before = {p.name: digest(p) for p in DEFAULT_SOURCE.iterdir() if p.is_file()}
    rng = np.random.get_state()
    initialize_store(tmp_path / "isolated.db")
    after = np.random.get_state()
    assert rng[0] == after[0] and np.array_equal(rng[1], after[1]) and rng[2:] == after[2:]
    assert Path.cwd() == cwd
    assert before == {p.name: digest(p) for p in DEFAULT_SOURCE.iterdir() if p.is_file()}
    assert not (DEFAULT_SOURCE / "munder_difflin.db").exists()


def test_cli_from_repository_root_creates_then_reopens(tmp_path):
    path = tmp_path / "cli.db"
    command = [sys.executable, "-B", "scripts/init_fulfillment.py", "--database", str(path)]
    first = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert first.returncode == 0, first.stdout + first.stderr
    before = digest(path)
    second = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert second.returncode == 0, second.stdout + second.stderr
    assert json.loads(first.stdout)["status"] == "CREATED"
    assert json.loads(second.stdout)["status"] == "REOPENED" and digest(path) == before


def test_source_changed_during_child_execution_not_published(source, tmp_path, monkeypatch):
    path = tmp_path / "source-race.db"
    original = subprocess.run
    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        with (source / "project_starter.py").open("a", encoding="utf-8") as handle:
            handle.write("\n# concurrent edit\n")
        return result
    monkeypatch.setattr("beavers_choice.persistence.initialization.subprocess.run", changed)
    with pytest.raises(InitializationError, match="SOURCE_CHANGED_DURING_INITIALIZATION"):
        initialize_store(path, source=source)
    assert not path.exists()


def test_unsupported_publication_fails_without_partial_store(tmp_path, monkeypatch):
    path = tmp_path / "unsupported.db"
    def denied(*args, **kwargs):
        raise OSError("Private filesystem details")
    monkeypatch.setattr("beavers_choice.persistence.initialization.os.link", denied)
    with pytest.raises(InitializationError, match="INITIALIZATION_FAILED"):
        initialize_store(path)
    assert not path.exists() and not list(tmp_path.glob(".initializing-*"))


def test_corrupt_manifest_does_not_reseed(seeded, tmp_path):
    path = tmp_path / "corrupt-manifest.db"
    shutil.copy2(seeded[0], path)
    with contextlib.closing(sqlite3.connect(path)) as connection:
        with connection:
            connection.execute("UPDATE source_manifest SET report_json='{}'")
    before = digest(path)
    with pytest.raises(InitializationError, match="STORE_MANIFEST_INVALID"):
        initialize_store(path)
    assert digest(path) == before


def test_unexpected_initializer_seed_is_rejected(source, tmp_path):
    path = tmp_path / "wrong-seed.db"
    with (source / "project_starter.py").open("a", encoding="utf-8") as handle:
        handle.write("\noriginal_init = init_database\n"
                     "def init_database(db_engine, seed=137):\n"
                     "    return original_init(db_engine, seed=138)\n")
    with pytest.raises(InitializationError, match="INITIAL_INVENTORY_MISMATCH"):
        initialize_store(path, source=source)
    assert not path.exists()
