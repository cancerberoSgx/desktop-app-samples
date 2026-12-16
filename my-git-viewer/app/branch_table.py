"""Filtering and sorting of the Branches table, kept free of wx for tests."""

from typing import List, Optional

from .models import Branch

SORT_NAME, SORT_CREATED, SORT_UPDATED, SORT_SUBJECT, SORT_AUTHOR = range(5)

_DAY = 24 * 60 * 60


def filter_branches(
    branches: List[Branch],
    now: float,
    name_contains: str = "",
    created_within_days: Optional[int] = None,
    updated_within_days: Optional[int] = None,
) -> List[Branch]:
    """Branches matching every given filter. A branch whose creation date is
    unknown never matches a creation filter."""
    needle = name_contains.strip().casefold()

    def matches(branch: Branch) -> bool:
        if needle not in branch.name.casefold():
            return False
        if created_within_days is not None and (
            branch.created_at is None or branch.created_at < now - created_within_days * _DAY
        ):
            return False
        return updated_within_days is None or branch.updated_at >= now - updated_within_days * _DAY

    return [branch for branch in branches if matches(branch)]


def sort_branches(branches: List[Branch], column: int, ascending: bool) -> List[Branch]:
    """Sorted by `column`, ties by name. Unknown creation dates always go
    last, whichever the direction."""
    keys = {
        SORT_NAME: lambda b: b.name.casefold(),
        SORT_CREATED: lambda b: b.created_at,
        SORT_UPDATED: lambda b: b.updated_at,
        SORT_SUBJECT: lambda b: b.subject.casefold(),
        SORT_AUTHOR: lambda b: b.author.casefold(),
    }
    key = keys[column]
    by_name = sorted(branches, key=lambda b: b.name.casefold())
    known = [b for b in by_name if key(b) is not None]
    unknown = [b for b in by_name if key(b) is None]
    return sorted(known, key=key, reverse=not ascending) + unknown
