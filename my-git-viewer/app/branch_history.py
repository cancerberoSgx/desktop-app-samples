"""Turns raw git output into a branch's merge/rebase tree. No wx and no git
calls, for tests; see git_service.load_history for where the data comes from."""

import re
from typing import Dict, List, Tuple

from .models import HistoryEvent

# "rebase (finish): refs/heads/x onto <hash>", also written by
# "pull --rebase"; git before 2.26 wrote "rebase finished: ...".
_REBASE_MESSAGE = re.compile(r"(?:\(finish\)|finished): \S+ onto ([0-9a-f]{40,64})$")
_REFLOG_TIME = re.compile(r"@\{(\d+)")


def build_merge_events(
    tip: str, parents: Dict[str, List[str]], merges: Dict[str, Tuple[int, str]]
) -> List[HistoryEvent]:
    """Merges made on the branch itself (its first-parent chain), newest
    first, each with the merges it brought in nested below it.

    `parents` has every commit reachable from `tip`; `merges` maps each merge
    to its (timestamp, subject). Every merge appears once, under the oldest
    merge that brought it in.
    """
    events: List[HistoryEvent] = []
    visited = set()
    # A stack, not recursion: histories can nest thousands of levels deep.
    # Older merges are pushed last so they claim their commits first.
    pending = [(tip, events)]
    while pending:
        commit, siblings = pending.pop()
        # A parent is missing from `parents` in shallow clones.
        while commit in parents and commit not in visited:
            visited.add(commit)
            commit_parents = parents[commit]
            if not commit_parents:
                break
            if len(commit_parents) > 1:
                timestamp, subject = merges[commit]
                event = HistoryEvent(False, timestamp, subject, (commit, f"^{commit_parents[0]}"))
                siblings.append(event)
                pending.extend((side, event.children) for side in reversed(commit_parents[1:]))
            commit = commit_parents[0]
    return events


def parse_rebase_events(reflog: str) -> List[HistoryEvent]:
    """Completed rebases in a branch's reflog, given as
    "<new hash> NUL <ref>@{<unix time>} NUL <message>" lines."""
    events = []
    for line in reflog.split("\n"):
        if not line:
            continue
        new_tip, selector, message = line.split("\0")
        rebase = _REBASE_MESSAGE.search(message)
        time = _REFLOG_TIME.search(selector)
        if rebase and time:
            onto = rebase.group(1)
            events.append(HistoryEvent(True, int(time.group(1)), f"Rebased onto {onto[:7]}", (new_tip, f"^{onto}")))
    return events
