"""Helpers shared by the SQLAlchemy-based catalog modules."""

from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import sqlalchemy
from sqlalchemy.exc import DBAPIError

from ..models import DetailSection, QueryResult


class PermissionDeniedError(Exception):
    """The database refused to show something because the datasource's
    user lacks a privilege. The UI shows these inline ("Permission
    denied: ...") instead of as an error popup."""


# MySQL/MariaDB error numbers that mean "not allowed" rather than "broken":
# 1044 db access denied, 1142 table command denied, 1143 column command
# denied, 1227 needs a global privilege (PROCESS, SUPER, ...), 1370 routine
# command denied, 3530 (no such role granted) and 1045 (access denied).
_MYSQL_PERMISSION_ERRNOS = {1044, 1045, 1142, 1143, 1227, 1370, 3530}


def is_permission_error(exc: BaseException) -> bool:
    if isinstance(exc, PermissionDeniedError):
        return True
    orig = getattr(exc, "orig", exc)
    if getattr(orig, "pgcode", None) == "42501":  # psycopg2 insufficient_privilege
        return True
    args = getattr(orig, "args", ())
    if args and isinstance(args[0], int) and args[0] in _MYSQL_PERMISSION_ERRNOS:
        return True
    return False


def error_text(exc: BaseException) -> str:
    """The server's own message, without SQLAlchemy's "[SQL: ...]" and
    "(Background on this error ...)" trailers."""
    orig = getattr(exc, "orig", None)
    if orig is not None:
        args = getattr(orig, "args", ())
        if len(args) >= 2 and isinstance(args[0], int):  # pymysql: (errno, message)
            return f"{args[1]} (error {args[0]})"
        text = str(orig)
    else:
        text = str(exc)
    return text.strip().split("\nLINE ")[0].strip()


def describe_error(exc: BaseException) -> str:
    if is_permission_error(exc):
        return f"Permission denied: {error_text(exc)}"
    return error_text(exc)


def translate_error(exc: BaseException) -> BaseException:
    """Map a raw/SQLAlchemy permission failure to PermissionDeniedError so
    callers can tell it apart from a real error."""
    if isinstance(exc, PermissionDeniedError):
        return exc
    if is_permission_error(exc):
        return PermissionDeniedError(error_text(exc))
    return exc


def fetch_all(conn, sql: str, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    return [dict(row) for row in conn.execute(sqlalchemy.text(sql), params or {}).mappings().all()]


def fetch_one(conn, sql: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    row = conn.execute(sqlalchemy.text(sql), params or {}).mappings().first()
    return dict(row) if row is not None else None


def fetch_required(conn, sql: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """fetch_one for statements that always return a row (SELECT without FROM, aggregates...)."""
    row = fetch_one(conn, sql, params)
    if row is None:
        raise LookupError("The query returned no row.")
    return row


def fetch_result(conn, sql: str, params: Optional[Dict[str, Any]] = None) -> QueryResult:
    result = conn.execute(sqlalchemy.text(sql), params or {})
    columns = list(result.keys())
    return QueryResult(columns=columns, rows=[tuple(row) for row in result.fetchall()])


def fetch_first_working(conn, statements: Sequence[str], params: Optional[Dict[str, Any]] = None) -> QueryResult:
    """Run the first statement of `statements` that the server accepts -
    for views whose catalog differs across versions/flavours (MySQL vs
    MariaDB, old vs new Postgres). A permission error stops at once (a
    later alternative wouldn't be any more allowed); any other error moves
    on to the next alternative, and the last one's error is raised."""
    last_exc: Optional[BaseException] = None
    for sql in statements:
        try:
            return fetch_result(conn, sql, params)
        except DBAPIError as exc:
            if is_permission_error(exc):
                raise
            last_exc = exc
    assert last_exc is not None
    raise last_exc


def section(
    conn,
    title: str,
    sql: str,
    params: Optional[Dict[str, Any]] = None,
    transform: Optional[Callable[[List[str], List[tuple]], Tuple[List[str], List[tuple]]]] = None,
) -> DetailSection:
    """Run one section's query; a failure (most often a missing privilege)
    becomes that section's `error` instead of failing the whole object.
    Connections are opened in AUTOCOMMIT, so on postgres a failed
    statement doesn't poison the ones after it."""
    try:
        result = fetch_result(conn, sql, params)
    except DBAPIError as exc:
        return DetailSection(title=title, columns=[], rows=[], error=describe_error(exc))
    columns, rows = result.columns, result.rows
    if transform is not None:
        columns, rows = transform(columns, rows)
    return DetailSection(title=title, columns=columns, rows=rows)


def pivot(values: Iterable[Tuple[str, Any]]) -> QueryResult:
    """(label, value) pairs -> a two-column Property/Value result, for
    "overview" style server views."""
    return QueryResult(columns=["Property", "Value"], rows=[(label, fmt(value)) for label, value in values])


def fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (list, tuple)):
        return ", ".join(fmt(v) for v in value)
    return str(value)


def yes_no(value: Any) -> str:
    return "Yes" if value else "No"


def human_bytes(value: Any) -> str:
    if value is None:
        return ""
    try:
        size = float(value)
    except (TypeError, ValueError):
        return str(value)
    for unit in ("bytes", "kB", "MB", "GB", "TB"):
        if abs(size) < 1024 or unit == "TB":
            return f"{int(size):,} bytes" if unit == "bytes" else f"{size:,.1f} {unit} ({int(value):,} bytes)"
        size /= 1024
    return str(value)
