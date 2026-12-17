"""Parses `git diff` patches and arranges them for display. No wx and no git
calls, for tests; see git_service.load_file_diff for where patches come from."""

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from itertools import zip_longest
from typing import List, Optional, Tuple

CONTEXT, REMOVED, ADDED, HUNK = "context", "removed", "added", "hunk"

# Beyond these the viewer would freeze without being any more readable.
MAX_LINES = 20_000
MAX_LINE_LENGTH = 5_000
_MAX_COMPARED_LENGTH = 1_000

# Below this similarity two lines are unrelated rather than one being an
# edit of the other, so marking what they don't share would be noise.
_MIN_SIMILARITY = 0.5

_HUNK_HEADER = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_TOKEN = re.compile(r"\w+|\s+|[^\w\s]")


@dataclass
class DiffLine:
    kind: str
    text: str
    old_number: Optional[int] = None
    new_number: Optional[int] = None
    # (start, end) offsets in `text` of what changed within the line.
    changed_ranges: List[Tuple[int, int]] = field(default_factory=list)


# Left (old) and right (new) side of a row; None where a side has no line.
Row = Tuple[Optional[DiffLine], Optional[DiffLine]]


@dataclass
class FileDiff:
    lines: List[DiffLine]
    # Side by side; both sides of a context or hunk row are the same line.
    rows: List[Row]
    # Why there's nothing to show, or that not everything is shown.
    note: str = ""


def parse_patch(patch: str) -> FileDiff:
    """Parse the patch of a single file."""
    lines: List[DiffLine] = []
    header: List[str] = []
    old = new = old_left = new_left = 0
    note = ""
    for raw in patch.split("\n"):
        in_hunk = old_left > 0 or new_left > 0
        if not in_hunk and not raw.startswith("\\"):
            # Hunks are delimited by their line counts, not by how lines
            # look: a removed "-- x" reads "--- x", like a file header.
            match = _HUNK_HEADER.match(raw)
            if not match:
                header.append(raw)
                continue
            old, new = int(match.group(1)), int(match.group(3))
            old_left, new_left = (int(match.group(g) or 1) for g in (2, 4))
            # Says nothing when the file is shown from its start. What git
            # appends (the enclosing function) is cut: it could contain an
            # unclosed quote or comment and break the syntax highlighting.
            if lines or max(old, new) > 1:
                lines.append(DiffLine(HUNK, match.group(0)))
            continue
        if len(lines) >= MAX_LINES:
            note = f"Only the first {MAX_LINES:,} lines are shown"
            break
        # Git can be configured to strip the space of blank context lines.
        marker, text = raw[:1] or " ", raw[1:]
        if marker == "\\":
            # "\ No newline at end of file", about the line before it.
            lines.append(DiffLine(lines[-1].kind, raw))
        elif marker == "-":
            lines.append(DiffLine(REMOVED, text, old_number=old))
            old, old_left = old + 1, old_left - 1
        elif marker == "+":
            lines.append(DiffLine(ADDED, text, new_number=new))
            new, new_left = new + 1, new_left - 1
        else:
            lines.append(DiffLine(CONTEXT, text, old, new))
            old, old_left = old + 1, old_left - 1
            new, new_left = new + 1, new_left - 1

    rows = _arrange(lines)
    for left, right in rows:
        if left and right and left is not right:
            _show_line_ending_change(left, right)
    for line in lines:
        line.text = _printable(line.text)
    for left, right in rows:
        if left and right and left is not right:
            _mark_changes(left, right)
    return FileDiff(lines, rows, note if lines else _describe_header(header))


def _arrange(lines: List[DiffLine]) -> List[Row]:
    """Pair each run of removed lines with the added ones that follow it."""
    rows: List[Row] = []
    removed: List[DiffLine] = []
    added: List[DiffLine] = []

    def flush() -> None:
        rows.extend(zip_longest(removed, added))
        removed.clear()
        added.clear()

    for line in lines:
        if line.kind == REMOVED:
            if added:
                flush()
            removed.append(line)
        elif line.kind == ADDED:
            added.append(line)
        else:
            flush()
            rows.append((line, line))
    flush()
    return rows


def _show_line_ending_change(left: DiffLine, right: DiffLine) -> None:
    """Make CRLF vs LF visible when it's all that changed in a line."""
    if left.text != right.text and left.text.rstrip("\r") == right.text.rstrip("\r"):
        left.text = left.text.replace("\r", "␍")
        right.text = right.text.replace("\r", "␍")


def _printable(text: str) -> str:
    """One displayable line: the editor would break it at a carriage return
    and stop at a NUL."""
    if text.endswith("\r"):
        text = text[:-1]
    text = text.replace("\r", "␍").replace("\0", "␀")
    return text if len(text) <= MAX_LINE_LENGTH else text[:MAX_LINE_LENGTH] + "…"


def _mark_changes(left: DiffLine, right: DiffLine) -> None:
    if max(len(left.text), len(right.text)) > _MAX_COMPARED_LENGTH:
        return
    old, new = _TOKEN.findall(left.text), _TOKEN.findall(right.text)
    matcher = SequenceMatcher(None, old, new, autojunk=False)
    blocks = matcher.get_matching_blocks()
    # In characters: by tokens, spaces and brackets alone would look similar.
    shared = sum(len(token.strip()) for block in blocks for token in old[block.a:block.a + block.size])
    total = sum(len(token.strip()) for token in old + new)
    if not total or 2 * shared / total < _MIN_SIMILARITY:
        return
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag != "equal":
            _add_range(left, old, old_start, old_end)
            _add_range(right, new, new_start, new_end)


def _add_range(line: DiffLine, tokens: List[str], first: int, last: int) -> None:
    start = sum(map(len, tokens[:first]))
    end = start + sum(map(len, tokens[first:last]))
    if end > start:
        line.changed_ranges.append((start, end))


def _describe_header(header: List[str]) -> str:
    def has(prefix: str) -> bool:
        return any(line.startswith(prefix) for line in header)

    if has("Binary files "):
        return "Binary file: its changes can't be shown"
    reasons = []
    if has("rename from "):
        reasons.append("renamed")
    if has("old mode "):
        reasons.append("permissions changed")
    if reasons:
        return f"File {' and '.join(reasons)}, with no changes to its content"
    return "The file is empty" if has("new file ") or has("deleted file ") else "No changes"
