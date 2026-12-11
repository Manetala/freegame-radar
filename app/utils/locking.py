from __future__ import annotations

import os
import time
from pathlib import Path
from types import TracebackType
from typing import Callable


class LockError(RuntimeError):
    """Raised when another radar process already holds the database lock."""


class ProcessLock:
    """A small cross-platform process lock based on atomic file creation.

    GitHub Actions already serializes runs with a concurrency group; this lock
    protects manual/local runs from touching the same SQLite database at once.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        stale_after_seconds: float = 2 * 60 * 60,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self.stale_after_seconds = stale_after_seconds
        self._clock = clock
        self._held = False

    def _is_stale(self) -> bool:
        try:
            age = self._clock() - self.path.stat().st_mtime
        except OSError:
            return False
        return age > self.stale_after_seconds

    def acquire(self) -> "ProcessLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)

        for _ in range(2):
            try:
                descriptor = os.open(
                    self.path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                )
            except FileExistsError:
                if self._is_stale():
                    try:
                        self.path.unlink()
                    except OSError:
                        pass
                    continue
                raise LockError(
                    f"another FreeGame Radar run holds {self.path.name}; try again later"
                )

            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(f"pid={os.getpid()}\n")
            self._held = True
            return self

        raise LockError(f"could not acquire {self.path.name}")

    def release(self) -> None:
        if self._held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self._held = False

    def __enter__(self) -> "ProcessLock":
        return self.acquire()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()
