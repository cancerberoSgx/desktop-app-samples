from dataclasses import dataclass
from typing import Optional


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
