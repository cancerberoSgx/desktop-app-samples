"""Read-only access to local git repositories through the `git` command.

Everything here blocks, so UI code must call it through AsyncTaskRunner.
Nothing here may modify a repository. No wx imports, so it can be tested
without a display.
"""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .branch_history import build_merge_events, parse_rebase_events
from .file_diff import FileDiff, parse_patch
from .models import Branch, Commit, CommitPage, FileChange, HistoryEvent

TIMEOUT_SECONDS = 30

_BRANCH_FIELDS = (
    "%(refname:lstrip=2)",
    "%(HEAD)",
    "%(committerdate:unix)",
    "%(objectname:short)",
    "%(authorname)",
    "%(contents:subject)",
)

_COMMIT_FIELDS = ("%H", "%h", "%P", "%an", "%ae", "%at", "%cn", "%ct", "%s", "%B")

# The user's git config can't be allowed to change output that gets parsed.
_LOG = ("log", "--no-show-signature", "--no-color")

_FILE_STATUSES = {
    "A": "Added",
    "C": "Copied",
    "D": "Deleted",
    "M": "Modified",
    "R": "Renamed",
    "T": "Type changed",
}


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
    """The command's output, with every line ending as "\\n"."""
    return _run_git_exact(path, *args).replace("\r\n", "\n").replace("\r", "\n")


def _run_git_exact(path: str, *args: str) -> str:
    if not os.path.isdir(path):
        raise GitError(f"Folder not found: {path}")
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=path,
            env=_git_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            # Windows: don't flash a console window for every command.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} took longer than {TIMEOUT_SECONDS} seconds") from exc
    except OSError as exc:
        raise GitError(f"Could not run git: {exc}") from exc
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise GitError(message or f"git {args[0]} failed with exit code {result.returncode}")
    return result.stdout.decode("utf-8", "replace")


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


def load_history(path: str, branch: str) -> List[HistoryEvent]:
    """The branch's merges and rebases, newest first.

    Merges come from the commits. Git doesn't record rebases there, so they
    come from the local reflog: ones made elsewhere or expired are missing.
    """
    ref = f"refs/heads/{branch}"
    parents = {}
    tip = ""
    for line in _run_git(path, "rev-list", "--parents", ref, "--").splitlines():
        commit, *commit_parents = line.split()
        tip = tip or commit
        parents[commit] = commit_parents

    merges = {}
    for line in _run_git(path, *_LOG, "--merges", "--format=%H%x00%ct%x00%s", ref, "--").split("\n"):
        if line:
            commit, timestamp, subject = line.split("\0")
            merges[commit] = (int(timestamp), subject)

    reflog = _run_git(path, "reflog", "show", "--no-show-signature", "--no-color", "--date=unix",
                      "--format=%H%x00%gd%x00%gs", ref, "--")
    events = build_merge_events(tip, parents, merges) + parse_rebase_events(reflog)
    return sorted(events, key=lambda event: event.timestamp, reverse=True)


def list_commits(
    path: str, branch: str, revisions: Sequence[str], only_branch: bool, skip: int, limit: int
) -> CommitPage:
    """One page of the commits selected by `revisions`, newest first.
    `only_branch` leaves out the ones already in the default branch."""
    default_branch, default_refs = _find_default_branch(path, branch)
    selection = [*revisions, *(f"^{ref}" for ref in default_refs if only_branch), "--"]
    total = int(_run_git(path, "rev-list", "--count", *selection))
    output = _run_git(
        path, *_LOG, "--shortstat", "-M", "--diff-merges=first-parent", f"--skip={skip}", f"--max-count={limit}",
        f"--format=%x00{'%x00'.join(_COMMIT_FIELDS)}%x00", *selection,
    )
    # NUL can't appear in a commit, so the output is a flat sequence of the
    # fields followed by the stats text, which is blank for empty commits.
    values = output.split("\0")[1:]
    size = len(_COMMIT_FIELDS) + 1
    commits = [_parse_commit(values[i:i + size]) for i in range(0, len(values), size)]
    return CommitPage(commits, total, default_branch)


def _parse_commit(values: List[str]) -> Commit:
    (full_hash, short_hash, parents, author, email, authored, committer, committed, subject, message, stats) = values

    def count(noun: str) -> int:
        match = re.search(rf"(\d+) {noun}", stats)
        return int(match.group(1)) if match else 0

    return Commit(
        hash=full_hash,
        short_hash=short_hash,
        parents=tuple(parents.split()),
        author=author,
        author_email=email,
        authored_at=int(authored),
        committer=committer,
        committed_at=int(committed),
        subject=subject,
        message=message.strip(),
        files_changed=count("file"),
        insertions=count("insertion"),
        deletions=count("deletion"),
    )


def _find_default_branch(path: str, branch: str) -> Tuple[Optional[str], List[str]]:
    """Name of the repository's default branch and the refs it has, local and
    on origin: either one can be behind the other. (None, []) if `branch` is
    the default branch or there isn't any."""
    names = ["main", "master"]
    prefix = "refs/remotes/origin/"
    try:
        origin_head = _run_git(path, "symbolic-ref", "--quiet", f"{prefix}HEAD").strip()
        names.insert(0, origin_head[len(prefix):])
    except GitError:
        pass  # No origin, or it never recorded its default branch.
    candidates = {name: [f"refs/heads/{name}", f"{prefix}{name}"] for name in names}
    patterns = [ref for refs in candidates.values() for ref in refs]
    existing = set(_run_git(path, "for-each-ref", "--format=%(refname)", *patterns).splitlines())
    for name, refs in candidates.items():
        found = [ref for ref in refs if ref in existing]
        if found:
            return (None, []) if name == branch else (name, found)
    return None, []


def _trees(commit: Commit) -> List[str]:
    """`git diff-tree` arguments comparing the commit with its first parent."""
    return [commit.parents[0], commit.hash] if commit.parents else ["--root", "--no-commit-id", commit.hash]


def list_changed_files(path: str, commit: Commit) -> List[FileChange]:
    """Files changed by the commit, compared with its first parent."""
    output = _run_git(path, "diff-tree", "-r", "-M", "-z", "--raw", "--numstat", *_trees(commit))
    # First every file as ":<modes> <hashes> <status>", path(s); then every
    # file again, in the same order, as "<added> TAB <deleted> TAB <path>",
    # or with an empty path followed by both paths for renames.
    tokens = iter(output.split("\0")[:-1])
    files = []
    counts = []
    for token in tokens:
        if token.startswith(":"):
            status = token.rsplit(" ", 1)[1][0]
            old_path = next(tokens) if status in "RC" else None
            files.append((_FILE_STATUSES.get(status, status), next(tokens), old_path))
        else:
            added, deleted, file_path = token.split("\t", 2)
            if not file_path:
                next(tokens)
                next(tokens)
            counts.append((None, None) if added == "-" else (int(added), int(deleted)))
    return [FileChange(*file, *count) for file, count in zip(files, counts)]


def load_file_diff(path: str, commit: Commit, file: FileChange, whole_file: bool) -> FileDiff:
    """What the commit changed in one of its list_changed_files(), with a few
    lines around each change or with the whole file."""
    # Both paths, or git wouldn't see a rename. "literal": no wildcards.
    paths = [f":(literal){p}" for p in (file.old_path, file.path) if p]
    # Exact output: a file's carriage returns aren't ends of lines here.
    return parse_patch(_run_git_exact(
        path, "diff-tree", "-r", "-M", "--patch", "--no-color", "--no-ext-diff", "--no-textconv",
        f"--unified={10**8 if whole_file else 3}", *_trees(commit), "--", *paths,
    ))
