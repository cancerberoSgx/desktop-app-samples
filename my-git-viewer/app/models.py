from dataclasses import dataclass, field
from typing import List, Optional, Tuple


@dataclass
class Project:
    """A local folder containing a git repository."""

    id: Optional[int]
    name: str
    path: str
    description: Optional[str] = None


@dataclass(frozen=True)
class Branch:
    """A local branch. Timestamps are Unix seconds."""

    name: str
    is_current: bool
    updated_at: int
    commit: str
    subject: str
    author: str
    # Git records no creation date, so this comes from the branch's reflog:
    # None if there is no reflog, and only an upper bound ("created at this
    # time or earlier") if created_is_exact is False.
    created_at: Optional[int] = None
    created_is_exact: bool = False


@dataclass(frozen=True)
class Commit:
    """A row of the commits table. Timestamps are Unix seconds."""

    hash: str
    short_hash: str
    parents: Tuple[str, ...]
    author: str
    author_email: str
    authored_at: int
    committer: str
    committed_at: int
    subject: str
    message: str
    # Compared with the first parent, so a merge counts all it brought in.
    files_changed: int
    insertions: int
    deletions: int


@dataclass(frozen=True)
class CommitPage:
    commits: List[Commit]
    total: int
    # What "only this branch" compares with; None if the branch is itself
    # the default one, or there's no default branch.
    default_branch: Optional[str]


@dataclass(frozen=True)
class FileChange:
    """A file changed by a commit. Line counts are None for binary files."""

    status: str
    path: str
    old_path: Optional[str]
    insertions: Optional[int]
    deletions: Optional[int]


@dataclass
class HistoryEvent:
    """A merge or a rebase in a branch's history."""

    is_rebase: bool
    timestamp: int
    title: str
    # `git log` revisions selecting the commits it brought in or replayed.
    revisions: Tuple[str, ...]
    # Merges that were themselves brought in by this merge, newest first.
    children: List["HistoryEvent"] = field(default_factory=list)
