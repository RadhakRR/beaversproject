"""Explicit SQLite initialization and transaction ownership."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy import MetaData
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from beavers_choice.persistence.models import Base


class Database:
    """One engine per instance. No database is created by merely importing this module."""

    def __init__(self, url: str, *, metadata: MetaData | None = None):
        parsed = make_url(url)
        self.metadata = metadata if metadata is not None else Base.metadata
        if parsed.drivername != "sqlite" or not parsed.database:
            raise ValueError("Only sqlite:/// file URLs or sqlite:///:memory: are supported")
        if parsed.query:
            raise ValueError("SQLite URL query options are not supported")
        if parsed.database != ":memory:":
            Path(parsed.database).resolve().parent.mkdir(parents=True, exist_ok=True)
        options = {"poolclass": StaticPool} if parsed.database == ":memory:" else {}
        self.engine: Engine = create_engine(
            parsed, connect_args={"check_same_thread": False, "timeout": 15}, **options
        )

        @event.listens_for(self.engine, "connect")
        def configure_sqlite(connection, _record):
            # Disable sqlite3 legacy transaction mode, including for DDL and reads.
            connection.isolation_level = None
            cursor = connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        @event.listens_for(self.engine, "begin")
        def begin(connection):
            connection.exec_driver_sql("BEGIN")

    def initialize(self) -> None:
        """Create missing initial tables; this is not a schema migration engine."""
        self.metadata.create_all(self.engine)

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """Commit all repository writes together, or roll them all back."""
        with Session(self.engine, expire_on_commit=False) as session:
            with session.begin():
                yield session

    def close(self) -> None:
        self.engine.dispose()
