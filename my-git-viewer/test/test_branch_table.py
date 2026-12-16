from datetime import datetime

from app.branch_table import SORT_CREATED, SORT_NAME, SORT_UPDATED, filter_branches, sort_branches
from app.formatting import format_timestamp
from app.models import Branch

DAY = 24 * 60 * 60
NOW = 1_700_000_000


def branch(name, updated_days, created_days=None):
    return Branch(
        name=name,
        is_current=False,
        updated_at=NOW - updated_days * DAY,
        commit="abc1234",
        subject="",
        author="",
        created_at=None if created_days is None else NOW - created_days * DAY,
    )


BRANCHES = [branch("main", 1, 400), branch("Feature/login", 20, 25), branch("old-feature", 200)]


def names(branches):
    return [b.name for b in branches]


def test_filters():
    assert names(filter_branches(BRANCHES, NOW)) == names(BRANCHES)
    assert names(filter_branches(BRANCHES, NOW, name_contains=" FEATURE ")) == ["Feature/login", "old-feature"]
    assert names(filter_branches(BRANCHES, NOW, updated_within_days=7)) == ["main"]
    # Unknown creation dates don't match, however wide the range.
    assert names(filter_branches(BRANCHES, NOW, created_within_days=10_000)) == ["main", "Feature/login"]
    assert names(filter_branches(BRANCHES, NOW, "feature", 30, 30)) == ["Feature/login"]


def test_sorting():
    assert names(sort_branches(BRANCHES, SORT_NAME, True)) == ["Feature/login", "main", "old-feature"]
    assert names(sort_branches(BRANCHES, SORT_UPDATED, False)) == ["main", "Feature/login", "old-feature"]


def test_unknown_created_sorts_last_in_both_directions():
    assert names(sort_branches(BRANCHES, SORT_CREATED, True)) == ["main", "Feature/login", "old-feature"]
    assert names(sort_branches(BRANCHES, SORT_CREATED, False)) == ["Feature/login", "main", "old-feature"]


def test_format_timestamp():
    absolute = datetime.fromtimestamp(NOW).strftime("%Y-%m-%d %H:%M")
    assert format_timestamp(NOW, False, NOW + DAY) == absolute
    assert format_timestamp(NOW, True, NOW + 59) == "just now"
    assert format_timestamp(NOW, True, NOW + 60) == "1 minute ago"
    assert format_timestamp(NOW, True, NOW + 3 * DAY) == "3 days ago"
    assert format_timestamp(NOW, True, NOW + 800 * DAY) == "2 years ago"
    assert format_timestamp(NOW, True, NOW - 60) == absolute
