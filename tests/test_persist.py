from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

from app.database import Database
from app.persist import CommandResult, GitPersister, heartbeat_due
from tests.helpers import NOW, make_draft


class FakeGit:
    def __init__(
        self,
        *,
        status: str = "",
        last_commit: str = "0",
        push_failures: int = 0,
        pull_fails: bool = False,
    ) -> None:
        self.status_text = status
        self.last_commit = last_commit
        self.push_failures = push_failures
        self.pull_fails = pull_fails
        self.commands: list[list[str]] = []

    def __call__(self, args: list[str], cwd: Path) -> CommandResult:
        self.commands.append(list(args))
        if args[0] == "status":
            return CommandResult(0, self.status_text)
        if args[0] == "log":
            return CommandResult(0, self.last_commit + "\n")
        if args[0] == "push":
            if self.push_failures > 0:
                self.push_failures -= 1
                return CommandResult(1, "", "rejected (fetch first)")
            return CommandResult(0)
        if args[0] == "pull":
            if self.pull_fails:
                return CommandResult(1, "", "could not rebase")
            return CommandResult(0)
        if args[0] == "checkout":
            return CommandResult(0)
        if args[0] == "add":
            return CommandResult(0)
        if args[0] in {"commit", "rebase"}:
            return CommandResult(0)
        return CommandResult(0)


def make_persister(tmp_path: Path, git: FakeGit, db_path: Path) -> GitPersister:
    return GitPersister(
        tmp_path,
        db_path=db_path,
        state_file=Path("data/state_revision.txt"),
        heartbeat_file=Path("data/heartbeat.txt"),
        branch="main",
        runner=git,
    )


def create_db(path: Path) -> Database:
    db = Database(path)
    db.upsert_offer(make_draft(), NOW)
    return db


def test_meaningful_state_is_committed(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "freegame_radar.db"
    db = create_db(db_path)
    db.close()

    git = FakeGit(status=" M data/freegame_radar.db")
    persister = make_persister(tmp_path, git, db_path)
    assert persister.run(now=NOW) == 0

    assert (tmp_path / "data" / "state_revision.txt").read_text().strip() == "1"
    commands = [" ".join(command) for command in git.commands]
    assert any(command.startswith("add -- data/freegame_radar.db") for command in commands)
    assert any("commit -m chore(data): update radar state [skip ci]" in command for command in commands)
    assert any(command == "push origin HEAD:main" for command in commands)


def test_no_changes_means_no_empty_commit(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "freegame_radar.db"
    db = create_db(db_path)
    db.close()
    state = tmp_path / "data" / "state_revision.txt"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("1\n")
    (tmp_path / "data" / "heartbeat.txt").write_text("recent\n")

    # The scan touched last_seen_at, so the database file is dirty, but nothing
    # meaningful changed and the heartbeat is not due. No commit, no push.
    git = FakeGit(status=" M data/freegame_radar.db", last_commit=str(int(NOW.timestamp())))
    persister = make_persister(tmp_path, git, db_path)
    assert persister.run(now=NOW) == 0

    commands = [" ".join(command) for command in git.commands]
    assert not any(command.startswith("commit") for command in commands)
    assert not any(command.startswith("push") for command in commands)
    assert any(command.startswith("checkout -- data/freegame_radar.db") for command in commands)


def test_clean_worktree_means_no_commit(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "freegame_radar.db"
    db = create_db(db_path)
    db.close()
    state = tmp_path / "data" / "state_revision.txt"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("1\n")

    git = FakeGit(status="", last_commit=str(int(NOW.timestamp())))
    persister = make_persister(tmp_path, git, db_path)
    assert persister.run(now=NOW) == 0
    assert not any(command[0] == "commit" for command in git.commands)


def test_heartbeat_is_committed_when_repo_is_stale(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "freegame_radar.db"
    db = create_db(db_path)
    db.close()
    state = tmp_path / "data" / "state_revision.txt"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("1\n")

    stale = NOW - timedelta(days=40)
    git = FakeGit(
        status=" M data/freegame_radar.db\n?? data/heartbeat.txt",
        last_commit=str(int(stale.timestamp())),
    )
    persister = make_persister(tmp_path, git, db_path)
    assert persister.run(now=NOW, heartbeat=True) == 0

    heartbeat = tmp_path / "data" / "heartbeat.txt"
    assert heartbeat.exists()
    assert "2026-12-11T12:00:00Z" in heartbeat.read_text()
    commands = [" ".join(command) for command in git.commands]
    assert any("heartbeat [skip ci]" in command for command in commands)


def test_heartbeat_is_not_committed_when_recent(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "freegame_radar.db"
    db = create_db(db_path)
    db.close()
    state = tmp_path / "data" / "state_revision.txt"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("1\n")

    git = FakeGit(status="", last_commit=str(int(NOW.timestamp())))
    persister = make_persister(tmp_path, git, db_path)
    assert persister.run(now=NOW, heartbeat=True) == 0
    assert not (tmp_path / "data" / "heartbeat.txt").exists()
    assert not any(command[0] == "commit" for command in git.commands)


def test_rejected_push_is_rebased_and_retried_without_force(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "freegame_radar.db"
    db = create_db(db_path)
    db.close()

    git = FakeGit(status=" M data/freegame_radar.db", push_failures=2)
    persister = make_persister(tmp_path, git, db_path)
    assert persister.run(now=NOW) == 0

    commands = [" ".join(command) for command in git.commands]
    assert sum(command.startswith("push") for command in commands) == 3
    assert sum(command.startswith("pull --rebase") for command in commands) == 2
    assert not any("--force" in command or command.startswith("push -f") for command in commands)


def test_failed_rebase_does_not_force_push(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "freegame_radar.db"
    db = create_db(db_path)
    db.close()

    git = FakeGit(status=" M data/freegame_radar.db", push_failures=1, pull_fails=True)
    persister = make_persister(tmp_path, git, db_path)
    assert persister.run(now=NOW) == 1

    commands = [" ".join(command) for command in git.commands]
    assert any(command.startswith("rebase --abort") for command in commands)
    assert not any("--force" in command or command.startswith("push -f") for command in commands)


def test_revision_helpers_read_the_sqlite_state(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "freegame_radar.db"
    db = create_db(db_path)
    db.close()

    git = FakeGit()
    persister = make_persister(tmp_path, git, db_path)
    assert persister.db_revision() == 1
    assert persister.stored_revision() == 0
    persister.write_revision(1)
    assert persister.stored_revision() == 1

    # A corrupt database must not crash persistence; it is treated as revision 0.
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database")
    broken_persister = make_persister(tmp_path, git, broken)
    assert broken_persister.db_revision() == 0


def test_revision_helper_does_not_keep_the_database_file_open(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "freegame_radar.db"
    db = create_db(db_path)
    db.close()

    git = FakeGit()
    persister = make_persister(tmp_path, git, db_path)
    assert persister.db_revision() == 1
    # On Windows an open SQLite handle makes this fail; the helper must close it.
    renamed = db_path.with_name("renamed.db")
    db_path.rename(renamed)
    assert renamed.exists()


def test_heartbeat_due_logic() -> None:
    assert heartbeat_due(None, NOW) is True
    assert heartbeat_due(NOW - timedelta(days=29), NOW) is False
    assert heartbeat_due(NOW - timedelta(days=30), NOW) is True


def test_corrupt_state_file_is_treated_as_zero(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "freegame_radar.db"
    db = create_db(db_path)
    db.close()
    state = tmp_path / "data" / "state_revision.txt"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("garbage")

    git = FakeGit(status=" M data/freegame_radar.db")
    persister = make_persister(tmp_path, git, db_path)
    assert persister.stored_revision() == 0
    assert persister.run(now=NOW) == 0
    assert state.read_text().strip() == "1"
