from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import tempfile
from typing import Iterator, TextIO


class BenchmarkAlreadyRunningError(RuntimeError):
    pass


def benchmark_lock_path() -> Path:
    return Path(tempfile.gettempdir()) / f"agentic-feedback-benchmark-{os.getuid()}.lock"


@contextmanager
def exclusive_benchmark_run(lock_path: Path | None = None) -> Iterator[None]:
    path = lock_path or benchmark_lock_path()
    handle: TextIO = path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BenchmarkAlreadyRunningError(
                "Another benchmark or model-evaluation run is already active "
                f"(lock: {path}). Run one evaluation at a time."
            ) from exc
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid={os.getpid()}\n")
        handle.flush()
        yield
    finally:
        handle.close()
