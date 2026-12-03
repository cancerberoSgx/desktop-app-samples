"""How a single result-set value is turned into text for the UI.

Values arrive from the drivers as whatever Python type the DB-API layer
produced - `str` for text/varchar/xml, `dict`/`list` for postgres
json/jsonb/arrays and DuckDB STRUCT/LIST, `bytes`/`memoryview` for
bytea/BLOB, `datetime`/`Decimal`/`UUID`/... for the rest. Any of them can be
arbitrarily large (a 5 MB text column is perfectly legal), so the grid must
never be handed the full value: wx measures and lays out the whole string on
every repaint, which freezes the UI on scroll/resize. Instead the grid shows
`preview_text()` (bounded, single-line, computed once per page), and the full
value is only materialised on demand via `full_text()` (copy, value viewer).
"""

import json
from typing import Optional, Tuple

DEFAULT_PREVIEW_LENGTH = 300
MIN_PREVIEW_LENGTH = 20
MAX_PREVIEW_LENGTH = 10_000

NULL_TEXT = "NULL"
ELLIPSIS = "…"

# Module-level so every grid (data tabs, script results) shares one value;
# set from the `settings` table at startup and from Preferences.
_preview_length = DEFAULT_PREVIEW_LENGTH

# Whitespace that would make a grid cell multi-line or misaligned.
_ONE_LINE = str.maketrans({"\n": " ", "\r": " ", "\t": " ", "\v": " ", "\f": " "})


def get_preview_length() -> int:
    return _preview_length


def set_preview_length(length: int) -> None:
    global _preview_length
    _preview_length = max(MIN_PREVIEW_LENGTH, min(int(length), MAX_PREVIEW_LENGTH))


def _is_binary(value) -> bool:
    return isinstance(value, (bytes, bytearray, memoryview))


def _json_default(value):
    if _is_binary(value):
        return "\\x" + bytes(value).hex()
    return str(value)


def _json_dumps(value, indent: Optional[int] = None) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            default=_json_default,
            indent=indent,
            separators=None if indent else (",", ":"),
        )
    except (TypeError, ValueError):
        return str(value)


def full_text(value) -> str:
    """The complete value as text - used for copy and the value viewer.
    Can be very large; never call this from a paint path."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if _is_binary(value):
        return "\\x" + bytes(value).hex()
    if isinstance(value, (dict, list, tuple)):
        return _json_dumps(value)
    return str(value)


def format_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{num_bytes} B"  # unreachable


def value_size(value) -> int:
    """Approximate size in bytes, cheap enough to call on every cell of a
    page (no serialization of str/bytes; dict/list are serialized once)."""
    if value is None:
        return 0
    if _is_binary(value):
        return len(value) if not isinstance(value, memoryview) else value.nbytes
    if isinstance(value, str):
        # len() is characters; good enough as a size hint without encoding
        # a potentially multi-MB string just to count bytes.
        return len(value)
    return len(full_text(value))


def preview_text(value, max_len: Optional[int] = None) -> str:
    """Bounded, single-line text for one grid cell. Truncated values end with
    an ellipsis and their full size, e.g. `Lorem ipsum… [1.0 MB]`."""
    if value is None:
        return NULL_TEXT
    if max_len is None:
        max_len = _preview_length

    if _is_binary(value):
        total = value_size(value)
        text = "\\x" + bytes(value[: max_len // 2]).hex()
        if total > max_len // 2:
            return f"{text}{ELLIPSIS} [{format_size(total)}]"
        return text

    if isinstance(value, (dict, list, tuple)):
        text, complete = _json_head(value, max_len)
        if not complete:
            noun = "keys" if isinstance(value, dict) else "items"
            return f"{text[:max_len].translate(_ONE_LINE)}{ELLIPSIS} [{len(value):,} {noun}]"
        return text.translate(_ONE_LINE)

    text = value if isinstance(value, str) else str(value)
    if len(text) > max_len:
        return f"{text[:max_len].translate(_ONE_LINE)}{ELLIPSIS} [{format_size(len(text))}]"
    return text.translate(_ONE_LINE)


def _iter_json(value):
    """Compact JSON for `value`, yielded in small chunks so a caller can stop
    early. (`json.JSONEncoder.iterencode` can't be used for this: with the C
    accelerator it builds the complete output before yielding anything.)"""
    if isinstance(value, dict):
        yield "{"
        for i, (key, item) in enumerate(value.items()):
            if i:
                yield ","
            yield json.dumps(str(key), ensure_ascii=False)
            yield ":"
            yield from _iter_json(item)
        yield "}"
    elif isinstance(value, (list, tuple)):
        yield "["
        for i, item in enumerate(value):
            if i:
                yield ","
            yield from _iter_json(item)
        yield "]"
    elif value is None or isinstance(value, (bool, int, float, str)):
        yield json.dumps(value, ensure_ascii=False)
    else:
        yield json.dumps(_json_default(value), ensure_ascii=False)


def _json_head(value, max_len: int) -> Tuple[str, bool]:
    """First `max_len`+ characters of `value` as compact JSON, without
    serializing the rest - a 1 MB jsonb document would otherwise be fully
    encoded just to show 300 characters of it. Returns (text, complete)."""
    parts = []
    length = 0
    for chunk in _iter_json(value):
        if len(chunk) > max_len:  # one huge string value - don't copy it whole
            chunk = chunk[: max_len + 1]
        parts.append(chunk)
        length += len(chunk)
        if length > max_len:
            return "".join(parts), False
    return "".join(parts), True


def detect_kind(value) -> str:
    """'json' / 'xml' / 'binary' / 'text' / 'null' - drives how the value
    viewer formats and highlights the value."""
    if value is None:
        return "null"
    if _is_binary(value):
        return "binary"
    if isinstance(value, (dict, list, tuple)):
        return "json"
    if isinstance(value, str):
        head = value[:200].lstrip()
        if head[:1] in ("{", "["):
            return "json"
        if head[:1] == "<":
            return "xml"
    return "text"


def type_label(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, memoryview):
        return "bytes"
    return type(value).__name__


def hex_dump(data: bytes, width: int = 16) -> str:
    lines = []
    for offset in range(0, len(data), width):
        chunk = data[offset : offset + width]
        hex_part = " ".join(f"{b:02x}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{offset:08x}  {hex_part:<{width * 3 - 1}}  {ascii_part}")
    return "\n".join(lines)


def pretty_text(value) -> Tuple[str, str]:
    """(kind, text) for the value viewer: JSON pretty-printed, XML indented
    (best effort - falls back to the raw text if it doesn't parse), binary
    as a hex dump. Potentially slow for multi-MB values - run off the UI
    thread."""
    kind = detect_kind(value)
    if kind == "null":
        return kind, ""
    if kind == "binary":
        return kind, hex_dump(bytes(value))
    if kind == "json":
        if isinstance(value, str):
            try:
                return kind, _json_dumps(json.loads(value), indent=2)
            except ValueError:
                return "text", value
        return kind, _json_dumps(value, indent=2)
    if kind == "xml":
        try:
            import xml.dom.minidom

            pretty = xml.dom.minidom.parseString(value).toprettyxml(indent="  ")
            # minidom adds an XML declaration the source didn't have.
            if not value.lstrip().startswith("<?xml"):
                pretty = pretty.split("\n", 1)[1] if "\n" in pretty else pretty
            return kind, pretty
        except Exception:
            return kind, value
    return kind, full_text(value)


# Scintilla lays out a whole line at once: a single 5 MB line takes several
# seconds to display (wrapped or not), the same text in ~1000-char lines a
# fraction of a second.
LONG_LINE_CHARS = 10_000
_DISPLAY_LINE_CHARS = 1_000


def split_long_lines(text: str) -> Tuple[str, bool]:
    """Break any line longer than `LONG_LINE_CHARS` into ~1000-char display
    lines (at a space when there's one nearby). Returns (text, changed).
    Display-only: copy/save must keep using the original value."""
    if len(text) <= LONG_LINE_CHARS or not any(
        len(line) > LONG_LINE_CHARS for line in text.split("\n")
    ):
        return text, False
    out = []
    for line in text.split("\n"):
        if len(line) <= LONG_LINE_CHARS:
            out.append(line)
            continue
        start = 0
        while start < len(line):
            end = min(start + _DISPLAY_LINE_CHARS, len(line))
            if end < len(line):
                space = line.rfind(" ", start + _DISPLAY_LINE_CHARS // 2, end)
                if space != -1:
                    end = space + 1
            out.append(line[start:end])
            start = end
    return "\n".join(out), True

