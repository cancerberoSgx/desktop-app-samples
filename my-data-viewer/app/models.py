from dataclasses import dataclass, field
from typing import List, Optional, Tuple

DATASOURCE_TYPES = ("postgres", "mysql", "csv", "json", "sqlite")


@dataclass
class DatasourceField:
    """A user-declared (or inferred) column name/type for a csv datasource,
    persisted 1-N against its owning datasource so it can be reapplied the
    next time the datasource is loaded."""

    name: str
    type: str
    position: int = 0
    id: Optional[int] = None
    datasource_id: Optional[int] = None


@dataclass
class Datasource:
    id: Optional[int]
    name: str
    type: str
    profile_id: Optional[int] = None
    file_path: Optional[str] = None
    url: Optional[str] = None
    db_host: Optional[str] = None
    db_port: Optional[int] = None
    db_name: Optional[str] = None
    db_user: Optional[str] = None
    db_password: Optional[str] = None
    fields: List[DatasourceField] = field(default_factory=list)
    last_script_id: Optional[int] = None


@dataclass
class Script:
    """A saved SQL script belonging to one datasource (and its profile)."""

    id: Optional[int]
    name: str
    content: str = ""
    profile_id: Optional[int] = None
    datasource_id: Optional[int] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@dataclass
class Profile:
    id: Optional[int]
    name: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@dataclass
class ColumnInfo:
    name: str
    type: str
    constraints: str = ""
    default: str = ""
    comment: str = ""


@dataclass
class IndexInfo:
    name: str
    columns: List[str]
    # Short human label for what created the index - "primary key",
    # "unique constraint", "exclusion constraint", "unique index" or
    # "index" - so constraint-backed indexes are distinguishable in the list.
    kind: str = "index"
    # On-disk size in bytes, or None when the driver can't tell cheaply
    # (SQLite/no dbstat, MySQL without access to mysql.innodb_index_stats,
    # a Postgres lock timeout) - shown blank and sorted last.
    size_bytes: Optional[int] = None


@dataclass
class IndexColumnDetail:
    """One entry of an index's column list: a plain column or an
    expression, plus its per-column options (empty string = not
    applicable / the default). `included` marks a Postgres INCLUDE
    (non-key) column."""

    position: int
    expression: str
    sort: str = ""
    nulls: str = ""
    collation: str = ""
    opclass: str = ""
    included: bool = False


@dataclass
class IndexDetails:
    """Everything a driver can tell about one index, for the Index Details
    dialog. `properties` is an ordered (label, value) list rather than
    fixed fields, since postgres and sqlite expose very different sets."""

    name: str
    table: str
    properties: List[Tuple[str, str]]
    columns: List[IndexColumnDetail]
    create_sql: str


@dataclass
class QueryResult:
    columns: List[str]
    rows: List[tuple]


# ----------------------------------------------------------------------
# Database object browsing (Objects tree + Server tab) - see the
# "Database objects and server views" section in CLAUDE.md.
# ----------------------------------------------------------------------

# Every object kind a driver may report, in the order the Objects tree
# shows their folders. A driver only reports the kinds it supports
# (`object_kinds()`), so e.g. sqlite never shows a "Functions" folder.
KIND_LABELS = {
    "table": "Tables",
    "view": "Views",
    "materialized_view": "Materialized Views",
    "function": "Functions",
    "procedure": "Procedures",
    "sequence": "Sequences",
    "type": "Types",
    "trigger": "Triggers",
    "event": "Events",
}

KIND_SINGULAR = {
    "table": "Table",
    "view": "View",
    "materialized_view": "Materialized View",
    "function": "Function",
    "procedure": "Procedure",
    "sequence": "Sequence",
    "type": "Type",
    "trigger": "Trigger",
    "event": "Event",
}

# Kinds that hold rows, so the Objects tree opens them in the Fields/Data/
# Indexes panel instead of the plain details panel.
RELATION_KINDS = ("table", "view", "materialized_view")


@dataclass(frozen=True)
class DbObject:
    """One object listed in the Objects tree. `name` is the bare name used
    in SQL; `parent` is the owning table for objects only unique per table
    (triggers), and `signature` the identity arguments of an overloadable
    routine (postgres functions/procedures), so together with `schema`
    and `kind` they identify the object exactly."""

    kind: str
    schema: str
    name: str
    parent: Optional[str] = None
    signature: Optional[str] = None

    @property
    def display(self) -> str:
        if self.signature is not None:
            return f"{self.name}({self.signature})"
        if self.parent:
            return f"{self.name}  (on {self.parent})"
        return self.name


@dataclass
class DetailSection:
    """One tabular part of an object's details (its constraints, foreign
    keys, triggers, grants, ...). `error` replaces the rows when that one
    part couldn't be read - typically "Permission denied" - without failing
    the rest of the details."""

    title: str
    columns: List[str]
    rows: List[tuple] = field(default_factory=list)
    error: Optional[str] = None


@dataclass
class ObjectDetails:
    """Everything a driver can tell about one object: ordered (label,
    value) properties, any number of tabular sections, and its DDL (or
    source code). Rendered generically by `ObjectDetailsView`, so a new
    kind or dialect only needs driver code, no new UI."""

    properties: List[Tuple[str, str]] = field(default_factory=list)
    sections: List[DetailSection] = field(default_factory=list)
    ddl: str = ""


@dataclass(frozen=True)
class ServerView:
    """One entry of the Server tab: a read-only server/instance-level list
    (settings, roles, sessions, ...). `live` views change by the second
    (sessions, locks, activity counters) and offer auto-refresh."""

    key: str
    title: str
    description: str = ""
    live: bool = False
