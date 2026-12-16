import os
import re
import threading
import warnings
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Tuple, Union

import duckdb
import sqlalchemy
from sqlalchemy.exc import DBAPIError, SAWarning

from .catalog import duckdb_files as duckdb_catalog
from .catalog import mysql as mysql_catalog
from .catalog import postgres as postgres_catalog
from .catalog import sqlite as sqlite_catalog
from .catalog.common import PermissionDeniedError, translate_error
from .models import (
    ColumnInfo,
    Datasource,
    DbObject,
    IndexColumnDetail,
    IndexDetails,
    IndexInfo,
    ObjectDetails,
    QueryResult,
    ServerView,
)

__all__ = ["PermissionDeniedError"]  # re-exported for the UI

# Column reflection meets types SQLAlchemy has no class for (postgres enums,
# domains, composite types, PostGIS geometry, ...); it falls back to NullType
# and the Fields tab shows the type name anyway, so the warning is noise.
warnings.filterwarnings("ignore", message="Did not recognize type", category=SAWarning)


class CancelToken:
    """Best-effort cancellation handle for one long-running `execute_sql`
    call (and the per-table loops in export_to_parquet/
    export_schema_to_parquet) - held by TaskManager (see app/task_manager.py)
    on the UI thread while the actual work runs on a background thread.

    A driver about to block on a query registers a zero-arg `interrupt`
    callable (e.g. a DuckDB connection's `.interrupt()`, sqlite3's
    `.interrupt()`, psycopg2's `.cancel()`) via `_register` right before the
    blocking call, and `_unregister`s it right after. `cancel()` - called
    from the UI thread when the user clicks Cancel - fires every
    interrupt currently registered, which aborts the in-flight statement
    almost immediately; a driver with no such hook simply doesn't register
    one, and the call runs to completion unobserved (whatever it returns is
    then discarded, since the caller already treats this as canceled).

    `is_cancelled` additionally lets a pure-Python loop (no single query to
    interrupt) check between steps - e.g. export_to_parquet stops starting
    new tables once this is set, even though whichever table's query is
    already in flight can only be stopped via the interrupt above.
    """

    def __init__(self) -> None:
        self._event = threading.Event()
        self._interrupts: List[Callable[[], None]] = []
        self._lock = threading.Lock()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def _register(self, interrupt: Callable[[], None]) -> None:
        with self._lock:
            already_cancelled = self._event.is_set()
            if not already_cancelled:
                self._interrupts.append(interrupt)
        if already_cancelled:
            interrupt()  # cancel() ran before this call even started - abort right away

    def _unregister(self, interrupt: Callable[[], None]) -> None:
        with self._lock:
            if interrupt in self._interrupts:
                self._interrupts.remove(interrupt)

    def cancel(self) -> None:
        with self._lock:
            self._event.set()
            interrupts, self._interrupts = self._interrupts, []
        for interrupt in interrupts:
            try:
                interrupt()
            except Exception:
                pass  # best-effort - the call may already be finishing on its own


def get_driver(
    datasource: Datasource, column_types: Optional[Dict[str, str]] = None
) -> Union["CsvDriver", "JsonDriver", "SqliteDriver", "PostgresDriver", "MysqlDriver"]:
    """Return the driver object able to run operations against `datasource`.
    `column_types` (name -> DuckDB type) overrides auto-detection for csv -
    see DatasourceRepository, which loads them from `datasources_fields`."""
    if datasource.type == "csv":
        return CsvDriver(datasource.file_path, column_types=column_types)
    if datasource.type == "json":
        return JsonDriver(datasource.file_path, column_types=column_types)
    if datasource.type == "sqlite":
        return SqliteDriver(datasource)
    if datasource.type == "postgres":
        return PostgresDriver(datasource)
    if datasource.type == "mysql":
        return MysqlDriver(datasource)
    raise ValueError(f"Unknown datasource type: {datasource.type!r}")


def driver_class(datasource_type: str) -> type:
    """The driver class for a datasource type, for the static capability
    queries (`object_kinds`, `detail_tabs`, `server_views`, `quote_ident`)
    that the UI asks on its own thread - no connection, no construction."""
    classes = {
        "csv": CsvDriver,
        "json": JsonDriver,
        "sqlite": SqliteDriver,
        "postgres": PostgresDriver,
        "mysql": MysqlDriver,
    }
    if datasource_type not in classes:
        raise ValueError(f"Unknown datasource type: {datasource_type!r}")
    return classes[datasource_type]


class _CatalogCapabilities:
    """Static description of what a driver can browse - see "Database
    objects and server views" in CLAUDE.md. Every driver class sets these
    three from its catalog module:

    - OBJECT_KINDS: the folders of the Objects tree (keys of KIND_LABELS).
    - DETAIL_TABS: kind -> titles of the extra tabs its details show,
      between the always-present "Properties" and "DDL" tabs. Known up
      front so the UI can build tabs before any query runs.
    - SERVER_VIEWS: the entries of the Server tab.

    The live counterparts are `list_schemas`, `list_objects`,
    `get_object_details` and `get_server_view` on each driver."""

    OBJECT_KINDS: Tuple[str, ...] = ()
    DETAIL_TABS: Dict[str, List[str]] = {}
    SERVER_VIEWS: List[ServerView] = []

    @classmethod
    def object_kinds(cls) -> Tuple[str, ...]:
        return cls.OBJECT_KINDS

    @classmethod
    def detail_tabs(cls, kind: str) -> List[str]:
        return list(cls.DETAIL_TABS.get(kind, []))

    @classmethod
    def server_views(cls) -> List[ServerView]:
        return list(cls.SERVER_VIEWS)

    @staticmethod
    def quote_ident(name: str) -> str:
        return _quote_ident(name)

    @classmethod
    def qualified_name(cls, schema: Optional[str], name: str) -> str:
        if not schema:
            return cls.quote_ident(name)
        return f"{cls.quote_ident(schema)}.{cls.quote_ident(name)}"


def _table_name_for(file_path: str) -> str:
    """Turn a CSV file's name into a usable SQL identifier."""
    stem = Path(file_path).stem
    name = re.sub(r"\W", "_", stem)
    if not name or name[0].isdigit():
        name = f"t_{name}"
    return name


class _DuckDbFileDriver(_CatalogCapabilities):
    """Shared behaviour of CsvDriver/JsonDriver: one file exposed as one
    queryable view on a throwaway in-memory DuckDB connection. Subclasses
    only say how to register the file (`_connect`)."""

    FILE_FORMAT = ""
    OBJECT_KINDS = duckdb_catalog.OBJECT_KINDS
    DETAIL_TABS = duckdb_catalog.DETAIL_TABS
    SERVER_VIEWS = duckdb_catalog.SERVER_VIEWS

    def __init__(self, file_path: str, column_types: Optional[Dict[str, str]] = None):
        self.file_path = file_path
        self.table_name = _table_name_for(file_path)
        self.column_types = column_types or {}

    def list_tables(self) -> List[str]:
        return [self.table_name]

    def list_columns(self, table: str, schema: Optional[str] = None) -> List[ColumnInfo]:
        con = self._connect()
        try:
            description = con.execute(f'SELECT * FROM "{self.table_name}" LIMIT 0').description
            return [ColumnInfo(name=col[0], type=str(col[1])) for col in description]
        finally:
            con.close()

    def list_indexes(self, table: str, schema: Optional[str] = None) -> List[IndexInfo]:
        return []  # a file has no indexes

    def get_index_details(self, table: str, index: str, schema: Optional[str] = None) -> IndexDetails:
        raise NotImplementedError(f"A {self.FILE_FORMAT.upper()} file has no indexes.")

    def test_connection(self) -> None:
        """Raises if the file can't be opened/parsed by DuckDB."""
        con = self._connect()
        con.close()

    def execute_sql(
        self,
        sql: str,
        params: Optional[Sequence[object]] = None,
        cancel_token: Optional[CancelToken] = None,
    ) -> QueryResult:
        con = self._connect()
        if cancel_token is not None:
            cancel_token._register(con.interrupt)
        try:
            cursor = con.execute(sql, params or [])
            columns = [col[0] for col in cursor.description] if cursor.description else []
            rows = cursor.fetchall()
            return QueryResult(columns=columns, rows=rows)
        finally:
            if cancel_token is not None:
                cancel_token._unregister(con.interrupt)
            con.close()

    # -- Objects tree / Server tab -------------------------------------
    @classmethod
    def qualified_name(cls, schema: Optional[str], name: str) -> str:
        return cls.quote_ident(name)  # the view lives in DuckDB's default schema

    def list_schemas(self, include_system: bool = False) -> Tuple[List[str], str]:
        return ["main"], "main"

    def list_objects(self, schema: str, include_system: bool = False) -> Dict[str, List[DbObject]]:
        return {"table": [DbObject(kind="table", schema=schema, name=self.table_name)]}

    def get_object_details(self, obj: DbObject) -> ObjectDetails:
        con = self._connect()
        try:
            return duckdb_catalog.get_object_details(con, obj, self.file_path, self.FILE_FORMAT, self.column_types)
        finally:
            con.close()

    def get_server_view(self, key: str) -> QueryResult:
        con = self._connect()
        try:
            return duckdb_catalog.get_server_view(con, key, self.file_path)
        finally:
            con.close()

    def _connect(self) -> duckdb.DuckDBPyConnection:
        raise NotImplementedError


class CsvDriver(_DuckDbFileDriver):
    """Exposes a single CSV file as one queryable SQL table, via DuckDB.

    Each call opens its own in-memory DuckDB connection and registers the
    CSV as a view named after the file - DuckDB reads the file directly
    (read_csv_auto), so this works without loading the whole file into
    Python memory first. `column_types` (name -> DuckDB type), when given,
    is passed through as the view's dtype override instead of letting
    DuckDB auto-detect every column.
    """

    FILE_FORMAT = "csv"

    def _connect(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(":memory:")
        # Registers the CSV as a view via DuckDB's relation API rather than
        # interpolating the file path into a SQL string.
        con.read_csv(self.file_path, dtype=self.column_types).create_view(self.table_name)
        return con


class JsonDriver(_DuckDbFileDriver):
    """Exposes a single JSON file as one queryable SQL table, via DuckDB's
    JSON reader - handles a top-level array of objects and newline-delimited
    JSON (ndjson) alike, since DuckDB auto-detects the layout (`format="auto"`
    by default). Mirrors CsvDriver: each call opens its own in-memory DuckDB
    connection and registers the file as a view via the relation API rather
    than interpolating the file path into a SQL string. `column_types` (name
    -> DuckDB type), when given, is passed through as the view's column-type
    override instead of letting DuckDB auto-detect every column.
    """

    FILE_FORMAT = "json"

    def _connect(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect(":memory:")
        con.read_json(self.file_path, columns=self.column_types or None).create_view(self.table_name)
        return con


class SqlAlchemyDriver(_CatalogCapabilities):
    """Base facade over a real SQL database, via SQLAlchemy - so adding
    another server-based driver (mysql, ...) means subclassing this and
    supplying a connection target, not re-implementing table/column/index
    introspection or query execution.

    Each call builds and disposes its own Engine (matching CsvDriver's
    open-per-call style) rather than keeping a pooled connection alive
    across calls.
    """

    def __init__(self, target: Union[str, sqlalchemy.engine.URL]):
        self.target = target

    def list_tables(self) -> List[str]:
        engine = self._make_engine()
        try:
            inspector = sqlalchemy.inspect(engine)
            names = set(inspector.get_table_names()) | set(inspector.get_view_names())
            return sorted(names)
        finally:
            engine.dispose()

    def list_columns(self, table: str, schema: Optional[str] = None) -> List[ColumnInfo]:
        engine = self._make_engine()
        try:
            inspector = sqlalchemy.inspect(engine)
            pk_columns = set(inspector.get_pk_constraint(table, schema=schema).get("constrained_columns") or [])
            single_unique = {
                tuple(u["column_names"])[0]
                for u in self._safe(lambda: inspector.get_unique_constraints(table, schema=schema), [])
                if len(u.get("column_names") or []) == 1
            }
            foreign = {}
            for fk in self._safe(lambda: inspector.get_foreign_keys(table, schema=schema), []):
                for local, remote in zip(fk.get("constrained_columns") or [], fk.get("referred_columns") or []):
                    target = fk.get("referred_table") or "?"
                    if fk.get("referred_schema") and fk.get("referred_schema") != schema:
                        target = f"{fk['referred_schema']}.{target}"
                    foreign.setdefault(local, []).append(f"FK \u2192 {target}({remote})")
            columns = []
            for col in inspector.get_columns(table, schema=schema):
                constraints = []
                if col["name"] in pk_columns:
                    constraints.append("PRIMARY KEY")
                if not col.get("nullable", True):
                    constraints.append("NOT NULL")
                if col["name"] in single_unique:
                    constraints.append("UNIQUE")
                if col.get("identity"):
                    constraints.append("IDENTITY")
                elif col.get("autoincrement") is True and self._reports_autoincrement:
                    constraints.append("AUTO_INCREMENT")
                computed = col.get("computed")
                if computed:
                    constraints.append(f"GENERATED AS ({computed.get('sqltext')})")
                constraints += foreign.get(col["name"], [])
                default = col.get("default")
                columns.append(
                    ColumnInfo(
                        name=col["name"],
                        type=str(col["type"]),
                        constraints=", ".join(constraints),
                        default="" if default is None or computed else str(default),
                        comment=col.get("comment") or "",
                    )
                )
            return columns
        finally:
            engine.dispose()

    # Only MySQL's reflection sets autoincrement=True from the column's
    # actual definition; other dialects report their default ("auto").
    _reports_autoincrement = False

    @staticmethod
    def _safe(fetch: Callable[[], list], fallback: list) -> list:
        """For optional column decorations: a dialect that can't reflect
        them (NotImplementedError) just leaves them out."""
        try:
            return fetch()
        except NotImplementedError:
            return fallback

    def list_indexes(self, table: str, schema: Optional[str] = None) -> List[IndexInfo]:
        engine = self._make_engine()
        try:
            inspector = sqlalchemy.inspect(engine)
            return [
                IndexInfo(name=index["name"], columns=list(index["column_names"]))
                for index in inspector.get_indexes(table, schema=schema)
            ]
        finally:
            engine.dispose()

    def get_index_details(self, table: str, index: str, schema: Optional[str] = None) -> IndexDetails:
        """Full metadata + CREATE statement for one index of `table` - only
        the per-dialect subclasses know how to read their catalogs."""
        raise NotImplementedError("Index details are not supported for this datasource type.")

    def test_connection(self) -> None:
        engine = self._make_engine()
        try:
            with engine.connect():
                pass
        finally:
            engine.dispose()

    def execute_sql(
        self,
        sql: str,
        params: Optional[Sequence[object]] = None,
        cancel_token: Optional[CancelToken] = None,
    ) -> QueryResult:
        engine = self._make_engine()
        try:
            if params:
                sql = self._translate_placeholders(engine, sql)
            raw_conn = engine.raw_connection()
            interrupt = self._interrupt_for(raw_conn, engine.dialect.name) if cancel_token is not None else None
            if interrupt is not None:
                cancel_token._register(interrupt)
            try:
                cursor = raw_conn.cursor()
                try:
                    if params:
                        cursor.execute(sql, list(params))
                    else:
                        # No parameters: hand the SQL over untouched. Passing an
                        # empty list still makes "format"-style DBAPIs
                        # (psycopg2, pymysql) %-interpolate it, which breaks a
                        # literal '%' (LIKE 'a%') in a script.
                        cursor.execute(sql)
                    columns = [col[0] for col in cursor.description] if cursor.description else []
                    rows = [tuple(row) for row in cursor.fetchall()]
                    return QueryResult(columns=columns, rows=rows)
                finally:
                    cursor.close()
            finally:
                if interrupt is not None:
                    cancel_token._unregister(interrupt)
                raw_conn.close()
        finally:
            engine.dispose()

    def _make_engine(self) -> sqlalchemy.engine.Engine:
        return sqlalchemy.create_engine(self.target)

    # -- Objects tree / Server tab -------------------------------------
    # Each call opens one AUTOCOMMIT connection (so on postgres a section
    # query failing - typically on a missing privilege - doesn't abort the
    # rest) and hands it to the dialect's catalog module. Permission
    # failures surface as PermissionDeniedError.
    CATALOG = None  # the app.catalog module for this dialect

    @contextmanager
    def _catalog_connection(self) -> Iterator[sqlalchemy.engine.Connection]:
        engine = self._make_engine()
        try:
            with engine.connect() as conn:
                conn = conn.execution_options(isolation_level="AUTOCOMMIT")
                try:
                    yield conn
                except DBAPIError as exc:
                    raise translate_error(exc) from exc
        finally:
            engine.dispose()

    def list_schemas(self, include_system: bool = False) -> Tuple[List[str], str]:
        with self._catalog_connection() as conn:
            return self.CATALOG.list_schemas(conn, include_system)

    def list_objects(self, schema: str, include_system: bool = False) -> Dict[str, List[DbObject]]:
        with self._catalog_connection() as conn:
            return self.CATALOG.list_objects(conn, schema)

    def get_object_details(self, obj: DbObject) -> ObjectDetails:
        with self._catalog_connection() as conn:
            return self.CATALOG.get_object_details(conn, obj)

    def get_server_view(self, key: str) -> QueryResult:
        with self._catalog_connection() as conn:
            return self.CATALOG.get_server_view(conn, key)

    @staticmethod
    def _interrupt_for(raw_conn, dialect_name: str) -> Optional[Callable[[], None]]:
        """A zero-arg callable that aborts `raw_conn`'s in-flight statement
        if invoked from another thread, or None if this dialect's DBAPI
        doesn't expose one - CancelToken then falls back to a plain abandon
        (the call runs to completion, its result just gets discarded)."""
        if dialect_name == "sqlite":
            return raw_conn.interrupt  # sqlite3.Connection.interrupt()
        if dialect_name == "postgresql":
            return raw_conn.cancel  # psycopg2 connection.cancel()
        return None

    @staticmethod
    def _translate_placeholders(engine: sqlalchemy.engine.Engine, sql: str) -> str:
        """Callers build SQL with '?' placeholders (DB-API "qmark" style, as
        used by sqlite3/duckdb) - translate to whatever paramstyle the
        underlying DBAPI driver actually expects."""
        paramstyle = engine.dialect.paramstyle
        if paramstyle == "qmark":
            return sql
        if paramstyle in ("format", "pyformat"):
            return sql.replace("?", "%s")
        raise NotImplementedError(f"Unsupported DBAPI paramstyle: {paramstyle!r}")


class SqliteDriver(SqlAlchemyDriver):
    """A local SQLite file (`datasource.file_path`), via SQLAlchemy - the
    sqlite3 DBAPI driver ships with the Python standard library, so unlike
    postgres this needs no extra dependency. Unlike CsvDriver/JsonDriver, an
    existing SQLite file already declares real column types and indexes, so
    table/column/index introspection is inherited as-is from
    SqlAlchemyDriver rather than needing a DuckDB-style type override.

    SQLAlchemy's sqlite driver silently creates an empty database file if
    the path doesn't exist yet, which would turn a typo'd path into a
    connection that "succeeds" against an empty db - `_make_engine` guards
    against that so a missing file surfaces as a clear error instead."""

    CATALOG = sqlite_catalog
    OBJECT_KINDS = sqlite_catalog.OBJECT_KINDS
    DETAIL_TABS = sqlite_catalog.DETAIL_TABS
    SERVER_VIEWS = sqlite_catalog.SERVER_VIEWS

    def __init__(self, datasource: Datasource):
        self.file_path = datasource.file_path
        super().__init__(sqlalchemy.engine.URL.create(drivername="sqlite", database=self.file_path))

    def list_objects(self, schema: str, include_system: bool = False) -> Dict[str, List[DbObject]]:
        with self._catalog_connection() as conn:
            return sqlite_catalog.list_objects(conn, schema, include_system)

    def get_server_view(self, key: str) -> QueryResult:
        with self._catalog_connection() as conn:
            return sqlite_catalog.get_server_view(conn, key, self.file_path or "")

    def _make_engine(self) -> sqlalchemy.engine.Engine:
        if not self.file_path or not os.path.exists(self.file_path):
            raise FileNotFoundError(f"SQLite file not found: {self.file_path!r}")
        return super()._make_engine()

    # SQLAlchemy's sqlite get_indexes() skips the "sqlite_autoindex_*"
    # indexes SQLite creates for PRIMARY KEY / UNIQUE constraints, so both
    # the list and the details read SQLite's own pragmas instead. The
    # table-valued pragma_* functions (SQLite >= 3.16) accept bound
    # parameters, unlike the PRAGMA statement form.
    _ORIGINS = {"c": "CREATE INDEX", "u": "UNIQUE constraint", "pk": "PRIMARY KEY constraint"}

    # Only the "main" schema exists on these connections, so `schema` is
    # accepted for interface parity and otherwise ignored.
    def list_indexes(self, table: str, schema: Optional[str] = None) -> List[IndexInfo]:
        engine = self._make_engine()
        try:
            with engine.connect() as conn:
                indexes = conn.execute(
                    sqlalchemy.text('SELECT name, "unique", origin FROM pragma_index_list(:t) ORDER BY seq DESC'),
                    {"t": table},
                ).mappings().all()
                result = []
                for index in indexes:
                    columns = [c.expression for c in self._index_columns(conn, index["name"])]
                    result.append(
                        IndexInfo(
                            name=index["name"],
                            columns=columns,
                            kind=self._kind_label(index["origin"], bool(index["unique"])),
                        )
                    )
                return result
        finally:
            engine.dispose()

    def get_index_details(self, table: str, index: str, schema: Optional[str] = None) -> IndexDetails:
        engine = self._make_engine()
        try:
            with engine.connect() as conn:
                info = conn.execute(
                    sqlalchemy.text('SELECT "unique", origin, partial FROM pragma_index_list(:t) WHERE name = :i'),
                    {"t": table, "i": index},
                ).mappings().first()
                if info is None:
                    raise LookupError(f"Index {index!r} not found on table {table!r}.")
                columns = self._index_columns(conn, index)
                stored_sql = conn.execute(
                    sqlalchemy.text("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = :i"),
                    {"i": index},
                ).scalar()
        finally:
            engine.dispose()

        unique = bool(info["unique"])
        origin = info["origin"]
        predicate = ""
        if stored_sql:
            match = re.search(r"\)\s*WHERE\s+(.*?)\s*;?\s*$", stored_sql, re.IGNORECASE | re.DOTALL)
            predicate = match.group(1) if match else ""
            create_sql = stored_sql.rstrip().rstrip(";") + ";"
        else:
            create_sql = self._synthesize_create_sql(table, index, unique, origin, columns)

        properties = [
            ("Name", index),
            ("Table", table),
            ("Kind", self._kind_label(origin, unique)),
            ("Unique", "Yes" if unique else "No"),
            ("Created by", self._ORIGINS.get(origin, origin)),
            ("Partial", "Yes" if info["partial"] else "No"),
        ]
        if predicate:
            properties.append(("Predicate (WHERE)", predicate))
        properties.append(("Column count", str(len(columns))))
        return IndexDetails(name=index, table=table, properties=properties, columns=columns, create_sql=create_sql)

    @staticmethod
    def _index_columns(conn, index: str) -> List[IndexColumnDetail]:
        rows = conn.execute(
            sqlalchemy.text('SELECT seqno, cid, name, "desc", coll FROM pragma_index_xinfo(:i) WHERE key = 1 ORDER BY seqno'),
            {"i": index},
        ).mappings().all()
        columns = []
        for row in rows:
            if row["cid"] == -2:
                expression = "<expression>"  # SQLite only keeps expression text in the CREATE statement
            elif row["cid"] == -1:
                expression = "rowid"
            else:
                expression = row["name"]
            columns.append(
                IndexColumnDetail(
                    position=row["seqno"] + 1,
                    expression=expression,
                    sort="DESC" if row["desc"] else "ASC",
                    collation="" if (row["coll"] or "BINARY").upper() == "BINARY" else row["coll"],
                )
            )
        return columns

    @staticmethod
    def _kind_label(origin: str, unique: bool) -> str:
        if origin == "pk":
            return "primary key"
        if origin == "u":
            return "unique constraint"
        return "unique index" if unique else "index"

    def _synthesize_create_sql(
        self, table: str, index: str, unique: bool, origin: str, columns: List[IndexColumnDetail]
    ) -> str:
        """SQLite stores no SQL for the automatic index behind a PRIMARY
        KEY / UNIQUE constraint - build the equivalent statement from its
        columns, clearly marked as generated."""
        parts = []
        for col in columns:
            part = _quote_ident(col.expression)
            if col.collation:
                part += f" COLLATE {col.collation}"
            if col.sort == "DESC":
                part += " DESC"
            parts.append(part)
        statement = (
            f"CREATE {'UNIQUE ' if unique else ''}INDEX {_quote_ident(index)}"
            f" ON {_quote_ident(table)} ({', '.join(parts)});"
        )
        return (
            f"-- Implicit index created by a {self._ORIGINS.get(origin, origin)} on {_quote_ident(table)}.\n"
            "-- SQLite stores no CREATE statement for it; the statement below is an\n"
            "-- equivalent generated from its columns. Names starting with \"sqlite_\"\n"
            "-- are reserved, so rename it before running it.\n"
            f"{statement}"
        )


class PostgresDriver(SqlAlchemyDriver):
    """Postgres via SQLAlchemy + psycopg2. Accepts either a full connection
    URL (`datasource.url`, e.g. postgresql://user:pass@host/dbname) or the
    separate host/port/name/user/password fields - the URL wins if both are
    set."""

    CATALOG = postgres_catalog
    OBJECT_KINDS = postgres_catalog.OBJECT_KINDS
    DETAIL_TABS = postgres_catalog.DETAIL_TABS
    SERVER_VIEWS = postgres_catalog.SERVER_VIEWS

    def __init__(self, datasource: Datasource):
        super().__init__(_postgres_connection_target(datasource))

    # Index lookups are scoped to the given schema, or to the default one
    # (current_schema()) when none is given. Native catalog queries are
    # used instead of inspector.get_indexes(), which leaves out the index
    # behind a PRIMARY KEY and doesn't expose method/size/definition etc.
    _CONSTRAINT_KINDS = {"p": "primary key", "u": "unique constraint", "x": "exclusion constraint"}
    _CONSTRAINT_LABELS = {"p": "PRIMARY KEY", "u": "UNIQUE", "x": "EXCLUDE"}

    _LIST_INDEXES_SQL = """
        SELECT i.relname AS name,
               ix.indisunique AS is_unique,
               con.contype AS contype,
               ARRAY(
                   SELECT pg_get_indexdef(ix.indexrelid, k, true)
                   FROM generate_series(1, ix.indnkeyatts) AS k
                   ORDER BY k
               ) AS columns
        FROM pg_index ix
        JOIN pg_class i ON i.oid = ix.indexrelid
        JOIN pg_class t ON t.oid = ix.indrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        LEFT JOIN pg_constraint con
               ON con.conindid = ix.indexrelid AND con.conrelid = ix.indrelid
              AND con.contype IN ('p', 'u', 'x')
        WHERE n.nspname = COALESCE(CAST(:schema AS text), current_schema()) AND t.relname = :table
        ORDER BY ix.indisprimary DESC, i.relname
    """

    # Kept out of _LIST_INDEXES_SQL: pg_relation_size() only stat()s the
    # index's files (no page reads), but it takes an AccessShareLock on each
    # index, which queues behind a pending ACCESS EXCLUSIVE (REINDEX, DROP
    # INDEX, ALTER TABLE...). Running it separately under a short
    # lock_timeout means such a wait costs only the sizes, not the listing.
    _INDEX_SIZES_SQL = """
        SELECT i.relname AS name, pg_relation_size(i.oid) AS size_bytes
        FROM pg_index ix
        JOIN pg_class i ON i.oid = ix.indexrelid
        JOIN pg_class t ON t.oid = ix.indrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        WHERE n.nspname = COALESCE(CAST(:schema AS text), current_schema()) AND t.relname = :table
    """
    _INDEX_SIZES_LOCK_TIMEOUT = "2s"

    _INDEX_DETAILS_SQL = """
        SELECT i.oid AS oid,
               n.nspname AS schema,
               am.amname AS method,
               pg_indexam_has_property(am.oid, 'can_order') AS can_order,
               ix.indisunique AS is_unique,
               ix.indisprimary AS is_primary,
               ix.indisexclusion AS is_exclusion,
               ix.indimmediate AS is_immediate,
               ix.indisclustered AS is_clustered,
               ix.indisvalid AS is_valid,
               ix.indisready AS is_ready,
               ix.indnkeyatts AS key_count,
               ix.indnatts AS column_count,
               pg_get_indexdef(ix.indexrelid) AS indexdef,
               pg_get_expr(ix.indpred, ix.indrelid, true) AS predicate,
               con.conname AS constraint_name,
               con.contype AS contype,
               CASE WHEN con.oid IS NOT NULL THEN pg_get_constraintdef(con.oid, true) END AS constraint_def,
               con.condeferrable AS deferrable,
               con.condeferred AS deferred,
               pg_relation_size(i.oid) AS size_bytes,
               pg_size_pretty(pg_relation_size(i.oid)) AS size_pretty,
               COALESCE(ts.spcname, '(database default)') AS tablespace,
               pg_get_userbyid(i.relowner) AS owner,
               i.reloptions AS options,
               obj_description(i.oid, 'pg_class') AS comment,
               format('%I.%I', n.nspname, t.relname) AS qualified_table,
               format('%I.%I', n.nspname, i.relname) AS qualified_index,
               CASE WHEN con.conname IS NOT NULL THEN format('%I', con.conname) END AS quoted_constraint,
               CASE WHEN obj_description(i.oid, 'pg_class') IS NOT NULL
                    THEN format('COMMENT ON INDEX %I.%I IS %L;', n.nspname, i.relname,
                                obj_description(i.oid, 'pg_class'))
               END AS comment_sql
        FROM pg_index ix
        JOIN pg_class i ON i.oid = ix.indexrelid
        JOIN pg_class t ON t.oid = ix.indrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        JOIN pg_am am ON am.oid = i.relam
        LEFT JOIN pg_tablespace ts ON ts.oid = i.reltablespace
        LEFT JOIN pg_constraint con
               ON con.conindid = ix.indexrelid AND con.conrelid = ix.indrelid
              AND con.contype IN ('p', 'u', 'x')
        WHERE n.nspname = COALESCE(CAST(:schema AS text), current_schema())
          AND t.relname = :table AND i.relname = :index
    """

    # int2vector/oidvector subscripts are 0-based; non-key (INCLUDE)
    # positions have no option/opclass/collation entries -> NULL.
    _INDEX_COLUMNS_SQL = """
        SELECT k AS position,
               pg_get_indexdef(ix.indexrelid, k, true) AS expression,
               k > ix.indnkeyatts AS included,
               ix.indoption[k - 1] AS option_bits,
               coll.collname AS collation,
               opc.opcname AS opclass,
               opc.opcdefault AS opclass_default
        FROM pg_index ix
        CROSS JOIN generate_series(1, ix.indnatts) AS k
        LEFT JOIN pg_collation coll
               ON coll.oid = ix.indcollation[k - 1] AND coll.collname <> 'default'
        LEFT JOIN pg_opclass opc ON opc.oid = ix.indclass[k - 1]
        WHERE ix.indexrelid = :oid
        ORDER BY k
    """

    def list_indexes(self, table: str, schema: Optional[str] = None) -> List[IndexInfo]:
        engine = self._make_engine()
        try:
            with engine.connect() as conn:
                params = {"table": table, "schema": schema}
                rows = conn.execute(sqlalchemy.text(self._LIST_INDEXES_SQL), params).mappings().all()
                sizes = self._index_sizes(conn, params)
        finally:
            engine.dispose()
        return [
            IndexInfo(
                name=row["name"],
                columns=list(row["columns"] or []),
                kind=self._CONSTRAINT_KINDS.get(row["contype"])
                or ("unique index" if row["is_unique"] else "index"),
                size_bytes=sizes.get(row["name"]),
            )
            for row in rows
        ]

    def _index_sizes(self, conn: sqlalchemy.engine.Connection, params: dict) -> Dict[str, int]:
        """Index name -> bytes, or {} if that couldn't be had without
        waiting on a lock (or failed otherwise) - the sizes are a nice to
        have, never a reason for the Indexes tab to fail. Runs in a
        savepoint so SET LOCAL and any error stay contained."""
        try:
            with conn.begin_nested():
                conn.execute(sqlalchemy.text(f"SET LOCAL lock_timeout = '{self._INDEX_SIZES_LOCK_TIMEOUT}'"))
                rows = conn.execute(sqlalchemy.text(self._INDEX_SIZES_SQL), params).all()
        except DBAPIError:
            return {}
        return {name: int(size) for name, size in rows if size is not None}

    def get_index_details(self, table: str, index: str, schema: Optional[str] = None) -> IndexDetails:
        engine = self._make_engine()
        try:
            with engine.connect() as conn:
                info = conn.execute(
                    sqlalchemy.text(self._INDEX_DETAILS_SQL), {"table": table, "index": index, "schema": schema}
                ).mappings().first()
                if info is None:
                    raise LookupError(f"Index {index!r} not found on table {table!r}.")
                column_rows = conn.execute(
                    sqlalchemy.text(self._INDEX_COLUMNS_SQL), {"oid": info["oid"]}
                ).mappings().all()
        finally:
            engine.dispose()

        columns = []
        for row in column_rows:
            sort = nulls = ""
            if info["can_order"] and not row["included"] and row["option_bits"] is not None:
                desc = bool(row["option_bits"] & 1)
                nulls_first = bool(row["option_bits"] & 2)
                sort = "DESC" if desc else "ASC"
                nulls = "NULLS FIRST" if nulls_first else "NULLS LAST"
            columns.append(
                IndexColumnDetail(
                    position=row["position"],
                    expression=row["expression"],
                    sort=sort,
                    nulls=nulls,
                    collation=row["collation"] or "",
                    opclass="" if row["opclass_default"] in (None, True) else row["opclass"],
                    included=bool(row["included"]),
                )
            )

        yes_no = lambda value: "Yes" if value else "No"  # noqa: E731
        contype = info["contype"]
        kind = self._CONSTRAINT_KINDS.get(contype) or ("unique index" if info["is_unique"] else "index")
        properties = [
            ("Name", index),
            ("Schema", info["schema"]),
            ("Table", table),
            ("Kind", kind),
            ("Access method", info["method"]),
            ("Unique", yes_no(info["is_unique"])),
            ("Primary key", yes_no(info["is_primary"])),
            ("Exclusion", yes_no(info["is_exclusion"])),
        ]
        if info["constraint_name"]:
            properties.append(("Constraint", f"{info['constraint_name']} ({info['constraint_def']})"))
            properties.append(
                ("Deferrable", "No" if not info["deferrable"] else ("Initially deferred" if info["deferred"] else "Initially immediate"))
            )
        properties += [
            ("Partial", yes_no(info["predicate"])),
        ]
        if info["predicate"]:
            properties.append(("Predicate (WHERE)", info["predicate"]))
        properties += [
            ("Key columns", str(info["key_count"])),
            ("Included columns", str(info["column_count"] - info["key_count"])),
            ("Size", f"{info['size_pretty']} ({info['size_bytes']:,} bytes)"),
            ("Tablespace", info["tablespace"]),
            ("Owner", info["owner"]),
            ("Clustered", yes_no(info["is_clustered"])),
            ("Valid", yes_no(info["is_valid"])),
            ("Ready", yes_no(info["is_ready"])),
            ("Immediate uniqueness check", yes_no(info["is_immediate"])),
        ]
        if info["options"]:
            properties.append(("Storage options", ", ".join(info["options"])))
        properties.append(("Comment", info["comment"] or ""))

        statements = []
        if info["constraint_name"]:
            statements.append(
                f"-- This index backs the {self._CONSTRAINT_LABELS[contype]} constraint "
                f"{info['quoted_constraint']}; it is normally created via:\n"
                f"-- ALTER TABLE {info['qualified_table']} ADD CONSTRAINT {info['quoted_constraint']} "
                f"{info['constraint_def']};"
            )
        statements.append(f"{info['indexdef']};")
        if info["comment_sql"]:
            statements.append(info["comment_sql"])
        return IndexDetails(
            name=index,
            table=table,
            properties=properties,
            columns=columns,
            create_sql="\n".join(statements),
        )


class MysqlDriver(SqlAlchemyDriver):
    """MySQL / MariaDB via SQLAlchemy + PyMySQL (pure Python, so nothing to
    compile or bundle). Like PostgresDriver it accepts a connection URL
    (mysql://user:pass@host/dbname - the scheme is mapped onto the PyMySQL
    driver) or the separate host/port/name/user/password fields. The
    datasource must name a database: that database is the one schema the
    Objects tree shows.

    Identifiers are quoted with backticks: MySQL treats "..." as a string
    literal unless the server runs with ANSI_QUOTES. PyMySQL has no way to
    cancel a running statement from another thread, so Cancel abandons the
    query (it runs to completion server-side, its result is discarded)."""

    CATALOG = mysql_catalog
    OBJECT_KINDS = mysql_catalog.OBJECT_KINDS
    DETAIL_TABS = mysql_catalog.DETAIL_TABS
    SERVER_VIEWS = mysql_catalog.SERVER_VIEWS
    _reports_autoincrement = True

    def __init__(self, datasource: Datasource):
        super().__init__(_mysql_connection_target(datasource))

    @staticmethod
    def quote_ident(name: str) -> str:
        return mysql_catalog.quote(name)

    def list_indexes(self, table: str, schema: Optional[str] = None) -> List[IndexInfo]:
        with self._catalog_connection() as conn:
            return mysql_catalog.list_indexes(conn, schema or self._current_database(conn), table)

    def get_index_details(self, table: str, index: str, schema: Optional[str] = None) -> IndexDetails:
        with self._catalog_connection() as conn:
            return mysql_catalog.get_index_details(conn, schema or self._current_database(conn), table, index)

    @staticmethod
    def _current_database(conn) -> str:
        return conn.execute(sqlalchemy.text("SELECT DATABASE()")).scalar() or ""


_URL_SCHEME_ALIASES = {
    # SQLAlchemy only knows "postgresql"; "postgres://" is what Heroku & co hand out.
    "postgres": "postgresql+psycopg2",
    "postgresql": "postgresql+psycopg2",
    # Without an explicit driver SQLAlchemy picks mysqlclient (MySQLdb), a C
    # extension this app doesn't ship - PyMySQL is the one in requirements.txt.
    "mysql": "mysql+pymysql",
    "mariadb": "mariadb+pymysql",
}


def _normalize_url(url: str) -> str:
    scheme, sep, rest = url.partition("://")
    if not sep:
        return url
    return f"{_URL_SCHEME_ALIASES.get(scheme.lower(), scheme)}://{rest}"


def _mysql_connection_target(datasource: Datasource) -> Union[str, sqlalchemy.engine.URL]:
    if datasource.url:
        return _normalize_url(datasource.url)
    if not datasource.db_host or not datasource.db_name:
        raise ValueError("MySQL datasource requires either a connection URL or a host and database name.")
    return sqlalchemy.engine.URL.create(
        drivername="mysql+pymysql",
        username=datasource.db_user or None,
        password=datasource.db_password or None,
        host=datasource.db_host,
        port=datasource.db_port,
        database=datasource.db_name,
        query={"charset": "utf8mb4"},
    )


def _postgres_connection_target(datasource: Datasource) -> Union[str, sqlalchemy.engine.URL]:
    if datasource.url:
        return _normalize_url(datasource.url)
    if not datasource.db_host or not datasource.db_name:
        raise ValueError(
            "Postgres datasource requires either a connection URL or a host and database name."
        )
    return sqlalchemy.engine.URL.create(
        drivername="postgresql+psycopg2",
        username=datasource.db_user or None,
        password=datasource.db_password or None,
        host=datasource.db_host,
        port=datasource.db_port,
        database=datasource.db_name,
    )


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def write_rows_to_parquet(
    columns: Sequence[str], rows: Sequence[Sequence[object]], output_path: str
) -> None:
    """Write a plain (columns, rows) result - as returned by any driver's
    `execute_sql` - to a single Parquet file, via a throwaway in-memory
    DuckDB connection. This is the one shared path every datasource type's
    export goes through: csv/json rows already came from DuckDB, and
    postgres/mysql rows are a fetched result set, but by the time they reach
    here it's just column names + row tuples either way, so there's nothing
    type-specific left to do.
    """
    con = duckdb.connect(":memory:")
    try:
        quoted_columns = ", ".join(_quote_ident(c) for c in columns)
        if rows:
            row_placeholders = ", ".join(f"({', '.join(['?'] * len(columns))})" for _ in rows)
            params = [value for row in rows for value in row]
            con.execute(
                f"CREATE TABLE export_data AS SELECT * FROM (VALUES {row_placeholders}) AS t({quoted_columns})",
                params,
            )
        else:
            # No rows to type-infer from - fall back to VARCHAR so the file
            # still has the right column names.
            column_defs = ", ".join(f"{_quote_ident(c)} VARCHAR" for c in columns)
            con.execute(f"CREATE TABLE export_data ({column_defs})")
        con.table("export_data").write_parquet(output_path)
    finally:
        con.close()


def infer_csv_columns(file_path: str) -> List[ColumnInfo]:
    """Sniff a CSV's column names/types via DuckDB, without registering a
    view - used by the "Infer types" button in the datasource dialog, before
    the datasource (and its file path) has necessarily been saved anywhere."""
    con = duckdb.connect(":memory:")
    try:
        relation = con.read_csv(file_path)
        return [
            ColumnInfo(name=name, type=str(dtype))
            for name, dtype in zip(relation.columns, relation.types)
        ]
    finally:
        con.close()


def infer_json_columns(file_path: str) -> List[ColumnInfo]:
    """Sniff a JSON file's column names/types via DuckDB (array-of-objects or
    ndjson alike), without registering a view - used by the "Infer types"
    button in the datasource dialog, before the datasource (and its file
    path) has necessarily been saved anywhere."""
    con = duckdb.connect(":memory:")
    try:
        relation = con.read_json(file_path)
        return [
            ColumnInfo(name=name, type=str(dtype))
            for name, dtype in zip(relation.columns, relation.types)
        ]
    finally:
        con.close()
