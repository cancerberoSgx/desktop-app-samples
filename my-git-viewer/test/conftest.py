"""Shared fixtures. Nothing is mocked: tests use a real in-memory SQLite
database with migrations applied, and real git repositories in tmp_path."""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterator

import pytest

# Make `app` importable regardless of the directory pytest is invoked from.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.migrator import run_migrations  # noqa: E402
from app.db.paths import migrations_dir  # noqa: E402
from app.repositories import ProjectRepository, SettingsRepository  # noqa: E402

Git = Callable[..., str]


@pytest.fixture()
def sqlite_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    run_migrations(conn, migrations_dir())
    yield conn
    conn.close()


@pytest.fixture()
def project_repo(sqlite_conn: sqlite3.Connection) -> ProjectRepository:
    return ProjectRepository(sqlite_conn)


@pytest.fixture()
def settings_repo(sqlite_conn: sqlite3.Connection) -> SettingsRepository:
    return SettingsRepository(sqlite_conn)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    return path


@pytest.fixture()
def git(repo: Path) -> Git:
    """Run git in `repo` (already initialised on branch "main"), isolated
    from the user's own git config. `at` sets the clock, in Unix seconds."""

    def run(*args: str, at: int = 1_700_000_000, cwd: Path = repo) -> str:
        env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Ada Tester",
            "GIT_AUTHOR_EMAIL": "ada@example.com",
            "GIT_COMMITTER_NAME": "Ada Tester",
            "GIT_COMMITTER_EMAIL": "ada@example.com",
            "GIT_AUTHOR_DATE": f"{at} +0000",
            "GIT_COMMITTER_DATE": f"{at} +0000",
        }
        return subprocess.run(
            ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
        ).stdout.strip()

    run("init", "--initial-branch=main")
    return run
