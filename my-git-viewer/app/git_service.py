"""Read-only access to local git repositories through the `git` command.

Everything here blocks, so UI code must call it through AsyncTaskRunner.
Nothing here may modify a repository. No wx imports, so it can be tested
without a display.
"""

import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .models import Branch

TIMEOUT_SECONDS = 30

_BRANCH_FIELDS = (
    "%(refname:lstrip=2)",
    "%(HEAD)",
    "%(committerdate:unix)",
    "%(objectname:short)",
    "%(authorname)",
    "%(contents:subject)",
)


class GitError(Exception):
    """A git command failed; the message is suitable for showing to the user."""


def _git_env() -> Dict[str, str]:
    # Inherited GIT_DIR & co. (e.g. app started from a git hook) would point
    # every command at that repository instead of the requested folder.
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                                                            "GIT_COMMON_DIR", "GIT_NAMESPACE")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C.UTF-8"
    # PyInstaller points LD_LIBRARY_PATH at its bundled libraries, which can
    # break system binaries such as git; it keeps the original in *_ORIG.
    if getattr(sys, "frozen", False):
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        env.pop("LD_LIBRARY_PATH", None)
        if original:
            env["LD_LIBRARY_PATH"] = original
    return env


def _run_git(path: str, *args: str) -> str:
    if not os.path.isdir(path):
        raise GitError(f"Folder not found: {path}")
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=path,
            env=_git_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT_SECONDS,
            # Windows: don't flash a console window for every command.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} took longer than {TIMEOUT_SECONDS} seconds") from exc
    except OSError as exc:
        raise GitError(f"Could not run git: {exc}") from exc
    if result.returncode != 0:
        raise GitError(result.stderr.strip() or f"git {args[0]} failed with exit code {result.returncode}")
    return result.stdout


def resolve_repo_root(path: str) -> str:
    """Root folder of the repository `path` is in (the repository folder
    itself for a bare one). Raises GitError if it isn't in a repository."""
    if _run_git(path, "rev-parse", "--is-bare-repository").strip() == "true":
        root = _run_git(path, "rev-parse", "--absolute-git-dir")
    else:
        root = _run_git(path, "rev-parse", "--show-toplevel")
    return os.path.normpath(root.rstrip("\r\n"))


def get_head_label(path: str) -> str:
    """Current branch name, or a "detached at <commit>" description."""
    try:
        return _run_git(path, "symbolic-ref", "--quiet", "--short", "HEAD").strip()
    except GitError:
        return f"detached at {_run_git(path, 'rev-parse', '--short', 'HEAD').strip()}"


def list_branches(path: str) -> List[Branch]:
    """Every local branch. One git call for all of them, plus one small file
    read per branch for the creation date."""
    output = _run_git(path, "for-each-ref", f"--format={'%00'.join(_BRANCH_FIELDS)}", "refs/heads")
    # Shared by all linked worktrees, unlike --git-dir. May be relative to cwd.
    common_dir = Path(path) / _run_git(path, "rev-parse", "--git-common-dir").rstrip("\r\n")

    branches = []
    for line in output.split("\n"):
        if not line:
            continue
        name, head, updated, commit, author, subject = line.split("\0")
        created_at, exact = _read_created(common_dir, name)
        branches.append(
            Branch(
                name=name,
                is_current=head == "*",
                updated_at=int(updated),
                commit=commit,
                subject=subject,
                author=author,
                created_at=created_at,
                created_is_exact=exact,
            )
        )
    return branches


def _read_created(common_dir: Path, branch: str) -> Tuple[Optional[int], bool]:
    """(timestamp, is_exact) of the oldest entry in the branch's reflog.

    Reads the first line of the log file directly: `git reflog` would walk
    the whole log and need a process per branch. An entry whose old commit is
    all zeros is the creation itself; otherwise earlier entries have expired
    and the branch is at least this old. (None, False) if there's no log,
    which includes repositories using the newer reftable storage.
    """
    try:
        with open(common_dir / "logs" / "refs" / "heads" / branch, "rb") as log:
            first_line = log.readline()
    except OSError:
        return None, False
    # "<old> <new> <name> <email> <unix time> <tz>\t<message>"
    fields = first_line.split(b"\t", 1)[0].split()
    try:
        return int(fields[-2]), not fields[0].strip(b"0")
    except (IndexError, ValueError):
        return None, False
