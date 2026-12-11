from __future__ import annotations

import os
import time

import pytest

from app.utils.locking import LockError, ProcessLock


def test_lock_prevents_two_runs(tmp_path) -> None:
    lock = ProcessLock(tmp_path / "radar.lock")
    lock.acquire()
    try:
        with pytest.raises(LockError):
            ProcessLock(tmp_path / "radar.lock").acquire()
    finally:
        lock.release()
    assert not (tmp_path / "radar.lock").exists()


def test_released_lock_can_be_reacquired(tmp_path) -> None:
    path = tmp_path / "radar.lock"
    with ProcessLock(path):
        assert path.exists()
    with ProcessLock(path):
        pass
    assert not path.exists()


def test_stale_lock_is_recovered(tmp_path) -> None:
    path = tmp_path / "radar.lock"
    path.write_text("pid=999\n")
    old = time.time() - 3 * 60 * 60
    os.utime(path, (old, old))

    with ProcessLock(path, stale_after_seconds=2 * 60 * 60):
        pass
    assert not path.exists()
