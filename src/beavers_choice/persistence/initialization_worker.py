"""Private initialization child: never invoke this against a working database."""

import argparse
import contextlib
import io
from pathlib import Path
import runpy

from sqlalchemy import create_engine
from sqlalchemy.engine import URL


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    # The parent supplies a fresh, private staging folder containing only the
    # four verified source files. Reject accidentally targeting a working file.
    database = args.database.resolve()
    if database.parent != Path.cwd().resolve() or database.exists() or database.name != "staging.db":
        return 2
    engine = create_engine(URL.create("sqlite", database=str(database)))
    namespace = None
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            namespace = runpy.run_path("project_starter.py", run_name="_starter_initialization_")
            namespace["init_database"](engine, seed=args.seed)
        return 0
    except Exception:
        # Do not return customer/source values, exception messages or credentials.
        return 1
    finally:
        engine.dispose()
        if namespace is not None:
            namespace["db_engine"].dispose()


if __name__ == "__main__":
    raise SystemExit(main())
