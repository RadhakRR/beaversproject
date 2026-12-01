"""Crash-released process lock: serialize workflow-enabled writes on one laptop."""

from contextlib import contextmanager
import os
from pathlib import Path

from beavers_choice.workflow.states import WorkflowError


@contextmanager
def workflow_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the file after unlocking: unlinking a lock file can create two lock identities.
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise WorkflowError("WORKFLOW_BUSY", "Another workflow request is running. Retry with the same request ID.") from None
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
