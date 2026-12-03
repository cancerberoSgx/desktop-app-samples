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


@dataclass
class IndexInfo:
    name: str
    columns: List[str]
    # Short human label for what created the index - "primary key",
    # "unique constraint", "exclusion constraint", "unique index" or
    # "index" - so constraint-backed indexes are distinguishable in the list.
    kind: str = "index"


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
