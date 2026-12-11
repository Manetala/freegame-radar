from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from app.config import Settings
from app.utils.dates import ensure_utc, to_iso_utc, utc_now
from app.utils.logging import setup_logging

logger = logging.getLogger(__name__)


@dataclass
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class GitError(RuntimeError):
    pass


def run_git(args: list[str], cwd: Path) -> CommandResult:
    completed = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return CommandResult(
        returncode=completed.returncode,
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
    )


def heartbeat_due(
    last_commit: datetime | None,
    now: datetime,
    *,
    max_age_days: int = 30,
) -> bool:
    if last_commit is None:
        return True
    return ensure_utc(now) - ensure_utc(last_commit) >= timedelta(days=max_age_days)


class GitPersister:
    """Commit the SQLite state to Git without ever overwriting newer history."""

    def __init__(
        self,
        repo: Path,
        *,
        db_path: Path,
        state_file: Path,
        heartbeat_file: Path,
        branch: str | None = None,
        runner: Callable[[list[str], Path], CommandResult] = run_git,
    ) -> None:
        self.repo = repo.resolve()
        self.db_path = db_path if db_path.is_absolute() else self.repo / db_path
        self.state_file = (
            state_file if state_file.is_absolute() else self.repo / state_file
        )
        self.heartbeat_file = (
            heartbeat_file
            if heartbeat_file.is_absolute()
            else self.repo / heartbeat_file
        )
        self.branch = branch or os.environ.get("GITHUB_REF_NAME") or "main"
        self._run = runner

    # ------------------------------------------------------------------
    # Git helpers
    # ------------------------------------------------------------------
    def _git(self, args: list[str]) -> CommandResult:
        return self._run(args, self.repo)

    def _relative(self, path: Path) -> str:
        try:
            return path.resolve().relative_to(self.repo).as_posix()
        except ValueError:
            return str(path)

    def status(self, paths: list[Path]) -> str:
        relative = [self._relative(path) for path in paths]
        result = self._git(["status", "--porcelain", "--", *relative])
        if result.returncode != 0:
            raise GitError("git status failed")
        return result.stdout.strip()

    def restore_file(self, path: Path) -> None:
        relative = self._relative(path)
        result = self._git(["checkout", "--", relative])
        if result.returncode != 0:
            logger.warning("Could not discard volatile changes in %s", relative)

    def last_commit_time(self) -> datetime | None:
        result = self._git(["log", "-1", "--format=%ct"])
        if result.returncode != 0:
            return None
        raw = result.stdout.strip().splitlines()
        if not raw:
            return None
        try:
            return datetime.fromtimestamp(int(raw[0]), tz=utc_now().tzinfo)
        except (ValueError, OSError):
            return None

    # ------------------------------------------------------------------
    # State helpers
    # ------------------------------------------------------------------
    def db_revision(self) -> int:
        if not self.db_path.exists():
            return 0
        try:
            conn = sqlite3.connect(str(self.db_path))
        except sqlite3.Error:
            return 0
        row = None
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'state_revision'"
            ).fetchone()
        except sqlite3.Error:
            return 0
        finally:
            conn.close()
        if not row:
            return 0
        try:
            return int(row[0])
        except (TypeError, ValueError):
            return 0

    def stored_revision(self) -> int:
        try:
            return int(self.state_file.read_text(encoding="utf-8").strip() or "0")
        except (OSError, ValueError):
            return 0

    def write_revision(self, revision: int) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(f"{revision}\n", encoding="utf-8")

    def write_heartbeat(self, now: datetime) -> None:
        self.heartbeat_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "heartbeat_at": to_iso_utc(now),
            "purpose": "keep the scheduled GitHub Actions workflow active",
        }
        self.heartbeat_file.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    # ------------------------------------------------------------------
    # Commit / push
    # ------------------------------------------------------------------
    def commit_and_push(self, paths: list[Path], message: str) -> None:
        relative = [self._relative(path) for path in paths]
        added = self._git(["add", "--", *relative])
        if added.returncode != 0:
            raise GitError("git add failed")

        committed = self._git(
            [
                "-c",
                "user.name=github-actions[bot]",
                "-c",
                "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                "commit",
                "-m",
                message,
            ]
        )
        if committed.returncode != 0:
            raise GitError("git commit failed")

        for attempt in range(3):
            pushed = self._git(["push", "origin", f"HEAD:{self.branch}"])
            if pushed.returncode == 0:
                return

            logger.warning("git push failed (attempt %s/3)", attempt + 1)

            pulled = self._git(["pull", "--rebase", "origin", self.branch])
            if pulled.returncode != 0:
                self._git(["rebase", "--abort"])
                raise GitError(
                    "could not synchronize with the remote branch; "
                    "the local database was left untouched"
                )

        raise GitError(
            "git push failed after 3 attempts; "
            "the remote database was not overwritten"
        )

    # ------------------------------------------------------------------
    # Main flow
    # ------------------------------------------------------------------
    def run(
        self,
        *,
        heartbeat: bool = False,
        now: datetime | None = None,
        message: str | None = None,
    ) -> int:
        now = ensure_utc(now or utc_now())
        try:
            current_revision = self.db_revision()
            previous_revision = self.stored_revision()
            meaningful = current_revision != previous_revision

            last_commit = self.last_commit_time()
            run_heartbeat = heartbeat and heartbeat_due(last_commit, now)

            if meaningful:
                self.write_revision(current_revision)
            if run_heartbeat:
                self.write_heartbeat(now)

            if not meaningful and not run_heartbeat:
                volatile = self.status([self.db_path])
                if volatile and not volatile.lstrip().startswith("??"):
                    logger.info(
                        "No meaningful state changes; discarding volatile database updates"
                    )
                    self.restore_file(self.db_path)
                else:
                    logger.info("No changes to persist")
                return 0

            if not meaningful and run_heartbeat:
                volatile = self.status([self.db_path])
                if volatile and not volatile.lstrip().startswith("??"):
                    self.restore_file(self.db_path)

            paths = [self.db_path]
            if meaningful:
                paths.append(self.state_file)
            if run_heartbeat:
                paths.append(self.heartbeat_file)

            status = self.status(paths)
            if not status:
                logger.info("No changes to commit")
                return 0

            default_message = (
                "chore: scheduled workflow heartbeat [skip ci]"
                if run_heartbeat and not meaningful
                else "chore(data): update radar state [skip ci]"
            )
            self.commit_and_push(paths, message or default_message)
            logger.info("Database state committed and pushed")
            return 0
        except GitError as exc:
            logger.error("%s", exc)
            return 1
        except OSError as exc:
            logger.error("Git persistence failed: %s", type(exc).__name__)
            return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.persist",
        description="Persist FreeGame Radar SQLite state to GitHub.",
    )
    parser.add_argument(
        "--heartbeat",
        action="store_true",
        help="create a heartbeat commit only if the repo had no commits for 30 days",
    )
    parser.add_argument("--message", default=None, help="git commit message")
    parser.add_argument("--branch", default=None, help="remote branch name")
    parser.add_argument("--repo", default=".", help="repository root")
    return parser


def main(argv: list[str] | None = None) -> int:
    setup_logging("INFO")
    args = build_parser().parse_args(argv)
    settings = Settings.from_env(load_file=True)
    repo = Path(args.repo)
    persister = GitPersister(
        repo,
        db_path=settings.database_path,
        state_file=Path("data/state_revision.txt"),
        heartbeat_file=Path("data/heartbeat.txt"),
        branch=args.branch,
    )
    return persister.run(heartbeat=args.heartbeat, message=args.message)


if __name__ == "__main__":
    raise SystemExit(main())
