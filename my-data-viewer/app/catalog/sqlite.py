"""SQLite catalog reader (sqlite_master + table-valued PRAGMA functions).

SQLite has one schema per connection ("main"), no users, no routines and no
sequences, so the tree shows only tables, views and triggers. The Server
tab covers the database file itself: PRAGMA settings, compile options and
per-table storage (via the optional dbstat virtual table).
"""

import os
import re
from typing import Dict, List, Tuple

import sqlalchemy
from sqlalchemy.exc import DBAPIError

from ..models import DbObject, DetailSection, ObjectDetails, QueryResult, ServerView
from .common import fetch_all, fetch_one, fetch_result, fmt, human_bytes, pivot, section

OBJECT_KINDS = ("table", "view", "trigger")

DETAIL_TABS: Dict[str, List[str]] = {
    "table": ["Constraints", "Foreign Keys", "Referenced By", "Triggers"],
    "view": ["Triggers"],
    "trigger": [],
}

SERVER_VIEWS = [
    ServerView("overview", "Overview", "SQLite library version and the database file's basics."),
    ServerView("pragmas", "Settings (PRAGMAs)", "Current values of SQLite's PRAGMA settings for this file."),
    ServerView("compile_options", "Compile Options", "Options the SQLite library was built with."),
    ServerView("functions", "Functions", "SQL functions available to queries (PRAGMA function_list)."),
    ServerView("collations", "Collations", "Available collating sequences."),
    ServerView("table_stats", "Table Statistics", "Disk space used per table and index (needs the dbstat virtual table).", live=True),
]

# Read-only PRAGMAs shown on the Settings view. Several are per-connection
# (cache_size, foreign_keys, ...): what's shown is this viewer's default.
_PRAGMAS = (
    "application_id", "auto_vacuum", "automatic_index", "busy_timeout", "cache_size", "cache_spill",
    "cell_size_check", "checkpoint_fullfsync", "defer_foreign_keys", "encoding", "foreign_keys",
    "freelist_count", "fullfsync", "hard_heap_limit", "journal_mode", "journal_size_limit",
    "legacy_alter_table", "locking_mode", "max_page_count", "mmap_size", "page_count", "page_size",
    "query_only", "read_uncommitted", "recursive_triggers", "reverse_unordered_selects", "schema_version",
    "secure_delete", "soft_heap_limit", "synchronous", "temp_store", "threads", "trusted_schema",
    "user_version", "wal_autocheckpoint",
)


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def list_schemas(conn, include_system: bool) -> Tuple[List[str], str]:
    return ["main"], "main"


def list_objects(conn, schema: str, include_system: bool = False) -> Dict[str, List[DbObject]]:
    objects: Dict[str, List[DbObject]] = {kind: [] for kind in OBJECT_KINDS}
    rows = fetch_all(conn, """
        SELECT type, name, tbl_name FROM sqlite_master
        WHERE type IN ('table', 'view', 'trigger') AND (:sys OR name NOT LIKE 'sqlite\\_%' ESCAPE '\\')
        ORDER BY name
        """, {"sys": include_system})
    for row in rows:
        kind = row["type"]
        parent = row["tbl_name"] if kind == "trigger" else None
        objects[kind].append(DbObject(kind=kind, schema=schema, name=row["name"], parent=parent))
    return objects


def get_object_details(conn, obj: DbObject) -> ObjectDetails:
    if obj.kind == "table":
        return _table_details(conn, obj)
    if obj.kind == "view":
        return _view_details(conn, obj)
    if obj.kind == "trigger":
        return _trigger_details(conn, obj)
    raise ValueError(f"Unsupported object kind: {obj.kind}")


def _master_sql(conn, kind: str, name: str):
    row = fetch_one(conn, "SELECT sql FROM sqlite_master WHERE type = :k AND name = :n", {"k": kind, "n": name})
    return row["sql"] if row else None


def _table_details(conn, obj: DbObject) -> ObjectDetails:
    sql = _master_sql(conn, "table", obj.name)
    if sql is None:
        raise LookupError(f"Table {obj.name} not found.")
    params = {"t": obj.name}
    columns = fetch_all(conn, "SELECT * FROM pragma_table_xinfo(:t)", params)
    properties = [("Name", obj.name), ("Schema", obj.schema), ("Columns", str(len(columns)))]
    try:
        info = fetch_one(conn, "SELECT type, wr, strict FROM pragma_table_list(:t) WHERE schema = 'main'", params)
    except DBAPIError:  # pragma_table_list needs SQLite 3.37+
        info = None
    if info:
        properties += [("Without ROWID", "Yes" if info["wr"] else "No"), ("Strict", "Yes" if info["strict"] else "No")]
    else:
        properties.append(("Without ROWID", "Yes" if re.search(r"\)\s*WITHOUT\s+ROWID", sql, re.IGNORECASE) else "No"))
    if re.search(r"\bAUTOINCREMENT\b", sql, re.IGNORECASE):
        try:
            seq = fetch_one(conn, "SELECT seq FROM sqlite_sequence WHERE name = :t", params)
        except DBAPIError:
            seq = None
        properties.append(("AUTOINCREMENT (last value)", fmt(seq["seq"]) if seq else "not used yet"))
    generated = [c["name"] for c in columns if c.get("hidden") in (2, 3)]
    if generated:
        properties.append(("Generated columns", ", ".join(generated)))

    sections = [
        _constraints_section(conn, obj.name, columns),
        section(conn, "Foreign Keys", """
            SELECT id, seq, "table", "from", "to", on_update, on_delete, "match"
            FROM pragma_foreign_key_list(:t) ORDER BY id, seq
            """, params, transform=_group_foreign_keys),
        _referenced_by_section(conn, obj.name),
        _triggers_section(conn, obj.name),
    ]
    statements = [sql.rstrip().rstrip(";") + ";"]
    for row in fetch_all(conn, "SELECT sql FROM sqlite_master WHERE type IN ('index', 'trigger') AND tbl_name = :t AND sql IS NOT NULL ORDER BY type, name", params):
        statements.append(row["sql"].rstrip().rstrip(";") + ";")
    return ObjectDetails(properties=properties, sections=sections, ddl="\n\n".join(statements))


def _constraints_section(conn, table: str, columns: List[dict]) -> DetailSection:
    rows = []
    pk = sorted((c for c in columns if c["pk"]), key=lambda c: c["pk"])
    if pk:
        rows.append(("PRIMARY KEY", "PRIMARY KEY", ", ".join(c["name"] for c in pk), ""))
    try:
        indexes = fetch_all(conn, 'SELECT name, origin FROM pragma_index_list(:t) WHERE origin = \'u\' ORDER BY seq DESC', {"t": table})
        for index in indexes:
            cols = fetch_all(conn, "SELECT name FROM pragma_index_info(:i) ORDER BY seqno", {"i": index["name"]})
            rows.append((index["name"], "UNIQUE", ", ".join(c["name"] or "<expression>" for c in cols), ""))
        inspector = sqlalchemy.inspect(conn)
        for check in inspector.get_check_constraints(table):
            rows.append((check.get("name") or "(unnamed)", "CHECK", "", check.get("sqltext") or ""))
        for col in columns:
            if col["notnull"] and not col["pk"]:
                rows.append((col["name"], "NOT NULL", col["name"], ""))
    except DBAPIError as exc:
        return DetailSection("Constraints", [], [], error=str(exc))
    return DetailSection("Constraints", ["Name", "Type", "Columns", "Check Clause"], rows)


def _group_foreign_keys(columns: List[str], rows: List[tuple]) -> Tuple[List[str], List[tuple]]:
    grouped: Dict[int, list] = {}
    for fk_id, _seq, ref_table, from_col, to_col, on_update, on_delete, match in rows:
        entry = grouped.setdefault(fk_id, [ref_table, [], [], on_update, on_delete, match])
        entry[1].append(from_col)
        entry[2].append(to_col or "(primary key)")
    out = [
        (f"#{fk_id}", ", ".join(e[1]), e[0], ", ".join(e[2]), e[3], e[4], e[5])
        for fk_id, e in sorted(grouped.items())
    ]
    return ["Id", "Columns", "References", "Referenced Columns", "On Update", "On Delete", "Match"], out


def _referenced_by_section(conn, table: str) -> DetailSection:
    try:
        tables = [r["name"] for r in fetch_all(conn, "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
        rows = []
        for other in tables:
            grouped: Dict[int, list] = {}
            for fk in fetch_all(conn, 'SELECT id, "table", "from", "to", on_update, on_delete FROM pragma_foreign_key_list(:t) ORDER BY id, seq', {"t": other}):
                if fk["table"].lower() != table.lower():
                    continue
                entry = grouped.setdefault(fk["id"], [[], [], fk["on_update"], fk["on_delete"]])
                entry[0].append(fk["from"])
                entry[1].append(fk["to"] or "(primary key)")
            for e in grouped.values():
                rows.append((other, ", ".join(e[0]), ", ".join(e[1]), e[2], e[3]))
    except DBAPIError as exc:
        return DetailSection("Referenced By", [], [], error=str(exc))
    return DetailSection("Referenced By", ["Table", "Columns", "Referenced Columns", "On Update", "On Delete"], rows)


def _triggers_section(conn, table: str) -> DetailSection:
    def transform(columns, rows):
        out = []
        for name, sql in rows:
            timing, event = _parse_trigger(sql or "")
            out.append((name, timing, event, sql))
        return ["Name", "Timing", "Event", "Definition"], out

    return section(conn, "Triggers", """
        SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :t ORDER BY name
        """, {"t": table}, transform=transform)


_TRIGGER_RE = re.compile(
    r"\bTRIGGER\b.*?\b(BEFORE|AFTER|INSTEAD\s+OF)?\s*\b(DELETE|INSERT|UPDATE(?:\s+OF\s+.+?)?)\s+ON\b",
    re.IGNORECASE | re.DOTALL,
)


def _parse_trigger(sql: str) -> Tuple[str, str]:
    match = _TRIGGER_RE.search(sql)
    if not match:
        return "", ""
    timing = re.sub(r"\s+", " ", (match.group(1) or "BEFORE")).upper()
    return timing, re.sub(r"\s+", " ", match.group(2)).strip()


def _view_details(conn, obj: DbObject) -> ObjectDetails:
    sql = _master_sql(conn, "view", obj.name)
    if sql is None:
        raise LookupError(f"View {obj.name} not found.")
    columns = fetch_all(conn, "SELECT name FROM pragma_table_info(:t)", {"t": obj.name})
    properties = [("Name", obj.name), ("Schema", obj.schema), ("Columns", str(len(columns)))]
    triggers = _triggers_section(conn, obj.name)
    statements = [sql.rstrip().rstrip(";") + ";"] + [row[3].rstrip().rstrip(";") + ";" for row in triggers.rows if row[3]]
    return ObjectDetails(properties=properties, sections=[triggers], ddl="\n\n".join(statements))


def _trigger_details(conn, obj: DbObject) -> ObjectDetails:
    sql = _master_sql(conn, "trigger", obj.name)
    if sql is None:
        raise LookupError(f"Trigger {obj.name} not found.")
    timing, event = _parse_trigger(sql)
    properties = [
        ("Name", obj.name),
        ("Table", obj.parent or ""),
        ("Timing", timing),
        ("Event", event),
        ("Level", "FOR EACH ROW (the only level SQLite supports)"),
    ]
    return ObjectDetails(properties=properties, sections=[], ddl=sql.rstrip().rstrip(";") + ";")


def get_server_view(conn, key: str, file_path: str) -> QueryResult:
    if key == "overview":
        counts = {r["type"]: r["n"] for r in fetch_all(conn, "SELECT type, COUNT(*) AS n FROM sqlite_master GROUP BY type")}
        scalar = lambda sql: conn.execute(sqlalchemy.text(sql)).scalar()  # noqa: E731
        page_size = scalar("PRAGMA page_size")
        page_count = scalar("PRAGMA page_count")
        free = scalar("PRAGMA freelist_count")
        return pivot([
            ("SQLite version", scalar("SELECT sqlite_version()")),
            ("File", file_path),
            ("File size", human_bytes(os.path.getsize(file_path)) if os.path.exists(file_path) else ""),
            ("Page size", human_bytes(page_size)),
            ("Pages (used / free)", f"{page_count:,} / {free:,}"),
            ("Encoding", scalar("PRAGMA encoding")),
            ("Journal mode", scalar("PRAGMA journal_mode")),
            ("Auto vacuum", {0: "NONE", 1: "FULL", 2: "INCREMENTAL"}.get(scalar("PRAGMA auto_vacuum"), "")),
            ("User version", scalar("PRAGMA user_version")),
            ("Application id", scalar("PRAGMA application_id")),
            ("Tables / views / indexes / triggers",
             f"{counts.get('table', 0)} / {counts.get('view', 0)} / {counts.get('index', 0)} / {counts.get('trigger', 0)}"),
        ])
    if key == "pragmas":
        rows = []
        for name in _PRAGMAS:
            try:
                value = conn.execute(sqlalchemy.text(f"PRAGMA {name}")).scalar()
            except DBAPIError:
                continue  # not compiled into this SQLite build
            rows.append((name, fmt(value)))
        return QueryResult(columns=["PRAGMA", "Value"], rows=rows)
    if key == "compile_options":
        return fetch_result(conn, 'SELECT compile_options AS "Option" FROM pragma_compile_options')
    if key == "functions":
        return fetch_result(conn, """
            SELECT name AS "Function", builtin AS "Built-in", type AS "Type", narg AS "Arguments"
            FROM pragma_function_list ORDER BY name, narg
            """)
    if key == "collations":
        return fetch_result(conn, 'SELECT name AS "Collation" FROM pragma_collation_list ORDER BY name')
    if key == "table_stats":
        return fetch_result(conn, """
            SELECT d.name AS "Name", COALESCE(m.type, 'internal') AS "Type", m.tbl_name AS "Table",
                   SUM(d.pgsize) AS "Bytes", COUNT(*) AS "Pages", SUM(d.ncell) AS "Cells",
                   SUM(d.unused) AS "Unused Bytes"
            FROM dbstat d LEFT JOIN sqlite_master m ON m.name = d.name
            GROUP BY d.name ORDER BY 4 DESC
            """)
    raise ValueError(f"Unknown server view: {key}")
