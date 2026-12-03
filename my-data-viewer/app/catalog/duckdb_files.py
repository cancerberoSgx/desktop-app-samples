"""Catalog reader for csv/json datasources.

The "database" is a throwaway in-memory DuckDB connection with the file
registered as one view, so there is only one object to describe; the Server
tab shows the DuckDB engine reading it (version, settings, extensions).
"""

import os
from datetime import datetime
from typing import Dict, List

import duckdb

from ..models import DbObject, ObjectDetails, QueryResult, ServerView
from .common import human_bytes, pivot

OBJECT_KINDS = ("table",)

DETAIL_TABS: Dict[str, List[str]] = {"table": []}

SERVER_VIEWS = [
    ServerView("overview", "Overview", "The source file and the DuckDB engine reading it."),
    ServerView("settings", "Settings", "DuckDB engine settings (duckdb_settings())."),
    ServerView("extensions", "Extensions", "DuckDB extensions and whether they are installed / loaded."),
]


def _rows(con: duckdb.DuckDBPyConnection, sql: str, params=None) -> QueryResult:
    cursor = con.execute(sql, params or [])
    return QueryResult(columns=[c[0] for c in cursor.description], rows=cursor.fetchall())


def _scalar(con: duckdb.DuckDBPyConnection, sql: str):
    row = con.execute(sql).fetchone()
    return row[0] if row else None


def get_object_details(con: duckdb.DuckDBPyConnection, obj: DbObject, file_path: str, file_format: str, column_types) -> ObjectDetails:
    column_count = len(con.execute(f'SELECT * FROM "{obj.name}" LIMIT 0').description)
    properties = [
        ("Name", obj.name),
        ("Kind", f"DuckDB view over a {file_format.upper()} file"),
        ("Source file", file_path),
    ]
    if os.path.exists(file_path):
        stat = os.stat(file_path)
        properties += [
            ("File size", human_bytes(stat.st_size)),
            ("File modified", datetime.fromtimestamp(stat.st_mtime).isoformat(sep=" ", timespec="seconds")),
        ]
    properties += [
        ("Columns", str(column_count)),
        ("Column types", "declared in the datasource (Infer types)" if column_types else "auto-detected by DuckDB"),
    ]
    reader = "read_csv" if file_format == "csv" else "read_json"
    option = "types" if file_format == "csv" else "columns"
    args = _literal(file_path)
    if column_types:
        pairs = ", ".join(f"{_literal(name)}: {_literal(type_)}" for name, type_ in column_types.items())
        args += f", {option} = {{{pairs}}}"
    ddl = (
        "-- How this viewer exposes the file to SQL: an in-memory DuckDB view,\n"
        "-- re-created for every query (nothing is ever written to the file).\n"
        f'CREATE VIEW "{obj.name}" AS\nSELECT * FROM {reader}({args});'
    )
    return ObjectDetails(properties=properties, sections=[], ddl=ddl)


def get_server_view(con: duckdb.DuckDBPyConnection, key: str, file_path: str) -> QueryResult:
    if key == "overview":
        version = _scalar(con, "SELECT version()")
        size = human_bytes(os.path.getsize(file_path)) if os.path.exists(file_path) else "(file not found)"
        return pivot([
            ("Engine", f"DuckDB {version} (in-memory)"),
            ("Source file", file_path),
            ("File size", size),
            ("Threads", _scalar(con, "SELECT current_setting('threads')")),
            ("Memory limit", _scalar(con, "SELECT current_setting('memory_limit')")),
        ])
    if key == "settings":
        return _rows(con, """
            SELECT name AS "Name", value AS "Value", description AS "Description", input_type AS "Type"
            FROM duckdb_settings() ORDER BY name
            """)
    if key == "extensions":
        return _rows(con, """
            SELECT extension_name AS "Extension", loaded AS "Loaded", installed AS "Installed",
                   extension_version AS "Version", description AS "Description"
            FROM duckdb_extensions() ORDER BY loaded DESC, installed DESC, extension_name
            """)
    raise ValueError(f"Unknown server view: {key}")


def _literal(text: str) -> str:
    return "'" + str(text).replace("'", "''") + "'"
