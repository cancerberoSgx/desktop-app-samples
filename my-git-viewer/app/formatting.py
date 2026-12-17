from datetime import datetime

_UNITS = (
    ("year", 365 * 24 * 60 * 60),
    ("month", 30 * 24 * 60 * 60),
    ("day", 24 * 60 * 60),
    ("hour", 60 * 60),
    ("minute", 60),
)


def format_timestamp(timestamp: int, relative: bool, now: float) -> str:
    """"3 days ago", or local "YYYY-MM-DD HH:MM". Dates in the future (clock
    skew, rewritten commits) are always absolute."""
    seconds = int(now - timestamp)
    if not relative or seconds < 0:
        return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")
    for unit, size in _UNITS:
        count = seconds // size
        if count:
            return f"{count} {unit}{'' if count == 1 else 's'} ago"
    return "just now"


def format_changes(files: int, insertions: int, deletions: int) -> str:
    """"3 files  +40 −12", or empty if nothing changed."""
    if not files:
        return ""
    return f"{files:,} file{'' if files == 1 else 's'}  +{insertions:,} −{deletions:,}"
