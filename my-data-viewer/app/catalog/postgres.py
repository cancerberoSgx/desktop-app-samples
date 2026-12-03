"""Postgres catalog reader (pg_catalog queries, Postgres 12+).

Every function takes an open SQLAlchemy connection (AUTOCOMMIT, see
`SqlAlchemyDriver._catalog_connection`) and returns the models from
`app/models.py`. Objects belonging to an extension (pg_trgm's functions,
PostGIS's types, ...) are left out of the tree, as pgAdmin does by default -
they are listed on the Server tab's "Extensions" view instead.
"""

from typing import Dict, List, Optional, Tuple

from ..models import DbObject, DetailSection, ObjectDetails, QueryResult, ServerView
from .common import fetch_all, fetch_first_working, fetch_one, fetch_required, fetch_result, fmt, human_bytes, pivot, section, yes_no

OBJECT_KINDS = ("table", "view", "materialized_view", "function", "procedure", "sequence", "type", "trigger")

DETAIL_TABS: Dict[str, List[str]] = {
    "table": ["Constraints", "Foreign Keys", "Referenced By", "Triggers", "Partitions", "Policies", "Grants", "Dependents"],
    "view": ["Dependencies", "Dependents", "Triggers", "Grants"],
    "materialized_view": ["Dependencies", "Dependents", "Grants"],
    "function": ["Grants"],
    "procedure": ["Grants"],
    "sequence": ["Grants"],
    "type": ["Members"],
    "trigger": [],
}

SERVER_VIEWS = [
    ServerView("overview", "Overview", "Server version, uptime and the connected database's basics."),
    ServerView("settings", "Settings", "Every server configuration parameter (pg_settings)."),
    ServerView("roles", "Roles", "Login and group roles with their attributes (pg_roles)."),
    ServerView("role_members", "Role Memberships", "Which role is a member of which (pg_auth_members)."),
    ServerView("privileges", "Database & Schema Privileges", "Privileges granted on this database and its schemas."),
    ServerView("default_privileges", "Default Privileges", "ALTER DEFAULT PRIVILEGES rules (pg_default_acl)."),
    ServerView("extensions", "Extensions", "Extensions installed in this database."),
    ServerView("tablespaces", "Tablespaces", "Tablespaces on the server."),
    ServerView("event_triggers", "Event Triggers", "Database-level DDL event triggers."),
    ServerView("foreign_servers", "Foreign Servers", "Foreign data wrappers' servers (postgres_fdw, ...)."),
    ServerView("publications", "Publications", "Logical replication publications in this database."),
    ServerView("sessions", "Sessions", "Connections to this database and what they are running (pg_stat_activity).", live=True),
    ServerView("locks", "Locks", "Locks held or awaited in this database, with blocking pids (pg_locks).", live=True),
    ServerView("database_stats", "Database Statistics", "Transaction, cache and I/O counters for this database.", live=True),
    ServerView("table_stats", "Table Statistics", "Per-table size, scans, live/dead rows and vacuum/analyze times.", live=True),
    ServerView("index_stats", "Index Usage", "Per-index size and how often each index is used.", live=True),
    ServerView("query_stats", "Query Statistics", "Most expensive statements (needs the pg_stat_statements extension).", live=True),
    ServerView("replication", "Replication", "Streaming replicas and replication slots.", live=True),
]

_SYSTEM_SCHEMA_FILTER = r"(n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\_%')"

_NOT_EXTENSION_MEMBER = """NOT EXISTS (
    SELECT 1 FROM pg_depend dep
    WHERE dep.classid = '{catalog}'::regclass AND dep.objid = {oid} AND dep.deptype = 'e')"""

_RELKIND_LABELS = {
    "r": "table", "p": "partitioned table", "v": "view", "m": "materialized view",
    "f": "foreign table", "S": "sequence", "c": "composite type", "i": "index", "I": "partitioned index",
}
_FK_ACTIONS = "WHEN 'a' THEN 'NO ACTION' WHEN 'r' THEN 'RESTRICT' WHEN 'c' THEN 'CASCADE' WHEN 'n' THEN 'SET NULL' WHEN 'd' THEN 'SET DEFAULT'"


# ----------------------------------------------------------------------
# Navigation
# ----------------------------------------------------------------------
def list_schemas(conn, include_system: bool) -> Tuple[List[str], str]:
    rows = fetch_all(
        conn,
        f"SELECT n.nspname AS name FROM pg_namespace n WHERE :sys OR {_SYSTEM_SCHEMA_FILTER} ORDER BY n.nspname",
        {"sys": include_system},
    )
    schemas = [r["name"] for r in rows]
    default = fetch_required(conn, "SELECT current_schema() AS s")["s"]
    if default not in schemas:
        default = "public" if "public" in schemas else (schemas[0] if schemas else "public")
    return schemas, default


def list_objects(conn, schema: str) -> Dict[str, List[DbObject]]:
    objects: Dict[str, List[DbObject]] = {kind: [] for kind in OBJECT_KINDS}
    relkind_map = {"r": "table", "p": "table", "f": "table", "v": "view", "m": "materialized_view", "S": "sequence"}
    for row in fetch_all(
        conn,
        f"""
        SELECT c.relname AS name, c.relkind AS relkind
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :s AND c.relkind IN ('r', 'p', 'f', 'v', 'm', 'S') AND NOT c.relispartition
          AND {_NOT_EXTENSION_MEMBER.format(catalog='pg_class', oid='c.oid')}
        ORDER BY c.relname
        """,
        {"s": schema},
    ):
        kind = relkind_map[row["relkind"]]
        objects[kind].append(DbObject(kind=kind, schema=schema, name=row["name"]))

    for row in fetch_all(
        conn,
        f"""
        SELECT p.proname AS name, pg_get_function_identity_arguments(p.oid) AS sig, p.prokind AS prokind
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = :s AND p.prokind IN ('f', 'w', 'p')
          AND {_NOT_EXTENSION_MEMBER.format(catalog='pg_proc', oid='p.oid')}
          -- leave out functions created implicitly with another object
          -- (a range type's constructor functions, ...)
          AND NOT EXISTS (SELECT 1 FROM pg_depend dep
                          WHERE dep.classid = 'pg_proc'::regclass AND dep.objid = p.oid AND dep.deptype = 'i')
        ORDER BY p.proname, 2
        """,
        {"s": schema},
    ):
        kind = "procedure" if row["prokind"] == "p" else "function"
        objects[kind].append(DbObject(kind=kind, schema=schema, name=row["name"], signature=row["sig"]))

    for row in fetch_all(
        conn,
        f"""
        SELECT t.typname AS name
        FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE n.nspname = :s
          AND (t.typtype IN ('e', 'd', 'r')
               OR (t.typtype = 'c' AND (SELECT c.relkind FROM pg_class c WHERE c.oid = t.typrelid) = 'c'))
          AND {_NOT_EXTENSION_MEMBER.format(catalog='pg_type', oid='t.oid')}
        ORDER BY t.typname
        """,
        {"s": schema},
    ):
        objects["type"].append(DbObject(kind="type", schema=schema, name=row["name"]))

    for row in fetch_all(
        conn,
        """
        SELECT t.tgname AS name, c.relname AS tbl
        FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :s AND NOT t.tgisinternal
        ORDER BY t.tgname, c.relname
        """,
        {"s": schema},
    ):
        objects["trigger"].append(DbObject(kind="trigger", schema=schema, name=row["name"], parent=row["tbl"]))
    return objects


# ----------------------------------------------------------------------
# Object details
# ----------------------------------------------------------------------
def get_object_details(conn, obj: DbObject) -> ObjectDetails:
    if obj.kind in ("table", "view", "materialized_view"):
        return _relation_details(conn, obj)
    if obj.kind in ("function", "procedure"):
        return _routine_details(conn, obj)
    if obj.kind == "sequence":
        return _sequence_details(conn, obj)
    if obj.kind == "type":
        return _type_details(conn, obj)
    if obj.kind == "trigger":
        return _trigger_details(conn, obj)
    raise ValueError(f"Unsupported object kind: {obj.kind}")


def _relation_details(conn, obj: DbObject) -> ObjectDetails:
    info = fetch_one(
        conn,
        """
        SELECT c.oid, c.relkind, c.relpersistence, c.relispartition, c.relrowsecurity, c.relforcerowsecurity,
               pg_get_userbyid(c.relowner) AS owner, COALESCE(ts.spcname, '(database default)') AS tablespace,
               c.reltuples::bigint AS est_rows, c.reloptions AS options, obj_description(c.oid, 'pg_class') AS comment,
               CASE WHEN c.relkind = 'p' THEN pg_get_partkeydef(c.oid) END AS partkey,
               pg_get_expr(c.relpartbound, c.oid) AS partbound,
               (SELECT string_agg(format('%I.%I', pn.nspname, pc.relname), ', ')
                  FROM pg_inherits i JOIN pg_class pc ON pc.oid = i.inhparent
                  JOIN pg_namespace pn ON pn.oid = pc.relnamespace WHERE i.inhrelid = c.oid) AS parents,
               pg_total_relation_size(c.oid) AS total_bytes, pg_relation_size(c.oid) AS heap_bytes,
               pg_indexes_size(c.oid) AS index_bytes,
               COALESCE(pg_total_relation_size(NULLIF(c.reltoastrelid, 0)), 0) AS toast_bytes,
               CASE WHEN c.relkind = 'm' THEN c.relispopulated END AS populated,
               format('%I.%I', n.nspname, c.relname) AS qualified
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_tablespace ts ON ts.oid = c.reltablespace
        WHERE n.nspname = :s AND c.relname = :n AND c.relkind IN ('r', 'p', 'f', 'v', 'm')
        """,
        {"s": obj.schema, "n": obj.name},
    )
    if info is None:
        raise LookupError(f"{obj.schema}.{obj.name} not found.")
    oid = info["oid"]
    relkind = info["relkind"]

    properties = [
        ("Name", obj.name),
        ("Schema", obj.schema),
        ("Kind", _RELKIND_LABELS.get(relkind, relkind) + (" (unlogged)" if info["relpersistence"] == "u" else "")),
        ("Owner", info["owner"]),
    ]
    if relkind in ("r", "p", "m"):
        properties += [
            ("Tablespace", info["tablespace"]),
            ("Estimated rows", f"{info['est_rows']:,}" if info["est_rows"] is not None and info["est_rows"] >= 0 else "unknown (never analyzed)"),
            ("Total size", human_bytes(info["total_bytes"])),
            ("Table size", human_bytes(info["heap_bytes"])),
            ("Indexes size", human_bytes(info["index_bytes"])),
            ("TOAST size", human_bytes(info["toast_bytes"])),
        ]
    if relkind == "m":
        properties.append(("Populated", yes_no(info["populated"])))
    if relkind == "v":
        view = fetch_one(
            conn,
            "SELECT is_updatable, check_option FROM information_schema.views WHERE table_schema = :s AND table_name = :n",
            {"s": obj.schema, "n": obj.name},
        )
        if view:
            properties += [("Updatable", view["is_updatable"]), ("Check option", view["check_option"])]
    if info["partkey"]:
        properties.append(("Partition key", info["partkey"]))
    if info["relispartition"]:
        properties.append(("Partition of", info["parents"] or ""))
        properties.append(("Partition bound", info["partbound"] or ""))
    elif info["parents"]:
        properties.append(("Inherits from", info["parents"]))
    if relkind in ("r", "p"):
        properties.append(("Row level security", yes_no(info["relrowsecurity"]) + (" (forced)" if info["relforcerowsecurity"] else "")))
    if relkind == "f":
        foreign = fetch_one(
            conn,
            "SELECT s.srvname, ft.ftoptions FROM pg_foreign_table ft JOIN pg_foreign_server s ON s.oid = ft.ftserver WHERE ft.ftrelid = :oid",
            {"oid": oid},
        )
        if foreign:
            properties += [("Foreign server", foreign["srvname"]), ("Foreign options", fmt(foreign["ftoptions"]))]
    if info["options"]:
        properties.append(("Storage options", ", ".join(info["options"])))
    if relkind in ("r", "p", "m"):
        stats = fetch_one(
            conn,
            """
            SELECT seq_scan, idx_scan, n_live_tup, n_dead_tup, n_tup_ins, n_tup_upd, n_tup_del,
                   last_vacuum, last_autovacuum, last_analyze, last_autoanalyze, vacuum_count, autovacuum_count
            FROM pg_stat_all_tables WHERE relid = :oid
            """,
            {"oid": oid},
        )
        if stats:
            properties += [
                ("Sequential scans", fmt(stats["seq_scan"])),
                ("Index scans", fmt(stats["idx_scan"])),
                ("Live rows", fmt(stats["n_live_tup"])),
                ("Dead rows", fmt(stats["n_dead_tup"])),
                ("Rows inserted / updated / deleted", f"{fmt(stats['n_tup_ins'])} / {fmt(stats['n_tup_upd'])} / {fmt(stats['n_tup_del'])}"),
                ("Last vacuum", fmt(stats["last_vacuum"])),
                ("Last autovacuum", fmt(stats["last_autovacuum"])),
                ("Last analyze", fmt(stats["last_analyze"])),
                ("Last autoanalyze", fmt(stats["last_autoanalyze"])),
                ("Vacuum count (manual / auto)", f"{fmt(stats['vacuum_count'])} / {fmt(stats['autovacuum_count'])}"),
            ]
    properties.append(("Comment", info["comment"] or ""))

    params = {"oid": oid}
    sections: List[DetailSection] = []
    titles = DETAIL_TABS[obj.kind]
    if "Constraints" in titles:
        sections.append(section(conn, "Constraints", f"""
            SELECT con.conname AS "Name",
                   CASE con.contype WHEN 'p' THEN 'PRIMARY KEY' WHEN 'u' THEN 'UNIQUE' WHEN 'c' THEN 'CHECK'
                        WHEN 'x' THEN 'EXCLUDE' WHEN 'n' THEN 'NOT NULL' WHEN 't' THEN 'CONSTRAINT TRIGGER'
                        ELSE con.contype::text END AS "Type",
                   pg_get_constraintdef(con.oid, true) AS "Definition",
                   CASE WHEN NOT con.condeferrable THEN 'No' WHEN con.condeferred THEN 'Initially deferred'
                        ELSE 'Initially immediate' END AS "Deferrable",
                   CASE WHEN con.convalidated THEN 'Yes' ELSE 'No' END AS "Validated",
                   CASE WHEN con.conislocal THEN 'No' ELSE 'Yes' END AS "Inherited"
            FROM pg_constraint con WHERE con.conrelid = :oid AND con.contype <> 'f'
            ORDER BY CASE con.contype WHEN 'p' THEN 0 WHEN 'u' THEN 1 ELSE 2 END, con.conname
            """, params))
    if "Foreign Keys" in titles:
        sections.append(section(conn, "Foreign Keys", f"""
            SELECT con.conname AS "Name", {_fk_columns('con.conkey', 'con.conrelid')} AS "Columns",
                   format('%I.%I', rn.nspname, rc.relname) AS "References",
                   {_fk_columns('con.confkey', 'con.confrelid')} AS "Referenced Columns",
                   CASE con.confupdtype {_FK_ACTIONS} END AS "On Update",
                   CASE con.confdeltype {_FK_ACTIONS} END AS "On Delete",
                   CASE con.confmatchtype WHEN 'f' THEN 'FULL' WHEN 'p' THEN 'PARTIAL' ELSE 'SIMPLE' END AS "Match",
                   pg_get_constraintdef(con.oid, true) AS "Definition"
            FROM pg_constraint con JOIN pg_class rc ON rc.oid = con.confrelid
            JOIN pg_namespace rn ON rn.oid = rc.relnamespace
            WHERE con.conrelid = :oid AND con.contype = 'f' ORDER BY con.conname
            """, params))
    if "Referenced By" in titles:
        sections.append(section(conn, "Referenced By", f"""
            SELECT format('%I.%I', tn.nspname, tc.relname) AS "Table", con.conname AS "Constraint",
                   {_fk_columns('con.conkey', 'con.conrelid')} AS "Columns",
                   {_fk_columns('con.confkey', 'con.confrelid')} AS "Referenced Columns",
                   CASE con.confupdtype {_FK_ACTIONS} END AS "On Update",
                   CASE con.confdeltype {_FK_ACTIONS} END AS "On Delete"
            FROM pg_constraint con JOIN pg_class tc ON tc.oid = con.conrelid
            JOIN pg_namespace tn ON tn.oid = tc.relnamespace
            WHERE con.confrelid = :oid AND con.contype = 'f' ORDER BY 1, 2
            """, params))
    if "Triggers" in titles:
        sections.append(section(conn, "Triggers", """
            SELECT t.tgname AS "Name", t.tgtype AS tgtype,
                   CASE t.tgenabled WHEN 'O' THEN 'Enabled' WHEN 'D' THEN 'Disabled'
                        WHEN 'R' THEN 'Replica only' WHEN 'A' THEN 'Always' END AS "Enabled",
                   format('%I.%I', pn.nspname, p.proname) AS "Function",
                   pg_get_triggerdef(t.oid, true) AS "Definition"
            FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid JOIN pg_namespace pn ON pn.oid = p.pronamespace
            WHERE t.tgrelid = :oid AND NOT t.tgisinternal ORDER BY t.tgname
            """, params, transform=_decode_trigger_types))
    if "Partitions" in titles:
        sections.append(section(conn, "Partitions", """
            SELECT format('%I.%I', n.nspname, c.relname) AS "Partition / Child",
                   COALESCE(pg_get_expr(c.relpartbound, c.oid), '(inheritance child)') AS "Bound",
                   CASE c.relkind WHEN 'p' THEN 'partitioned table' WHEN 'f' THEN 'foreign table' ELSE 'table' END AS "Kind",
                   c.reltuples::bigint AS "Est. Rows",
                   pg_size_pretty(pg_total_relation_size(c.oid)) AS "Size"
            FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE i.inhparent = :oid ORDER BY c.relname
            """, params))
    if "Policies" in titles:
        sections.append(section(conn, "Policies", """
            SELECT pol.polname AS "Name",
                   CASE pol.polcmd WHEN 'r' THEN 'SELECT' WHEN 'a' THEN 'INSERT' WHEN 'w' THEN 'UPDATE'
                        WHEN 'd' THEN 'DELETE' ELSE 'ALL' END AS "Command",
                   CASE WHEN pol.polpermissive THEN 'PERMISSIVE' ELSE 'RESTRICTIVE' END AS "Type",
                   CASE WHEN pol.polroles = '{0}' THEN 'PUBLIC'
                        ELSE (SELECT string_agg(quote_ident(r.rolname), ', ') FROM pg_roles r WHERE r.oid = ANY (pol.polroles))
                   END AS "Roles",
                   pg_get_expr(pol.polqual, pol.polrelid, true) AS "USING",
                   pg_get_expr(pol.polwithcheck, pol.polrelid, true) AS "WITH CHECK"
            FROM pg_policy pol WHERE pol.polrelid = :oid ORDER BY pol.polname
            """, params))
    if "Grants" in titles:
        sections.append(_acl_section(conn, "pg_class", "relacl", "relowner", "r", oid))
    if "Dependencies" in titles:
        sections.append(section(conn, "Dependencies", """
            SELECT DISTINCT format('%I.%I', tn.nspname, t.relname) AS "Object",
                   CASE t.relkind WHEN 'r' THEN 'table' WHEN 'p' THEN 'partitioned table' WHEN 'v' THEN 'view'
                        WHEN 'm' THEN 'materialized view' WHEN 'f' THEN 'foreign table' WHEN 'S' THEN 'sequence'
                        ELSE t.relkind::text END AS "Kind"
            FROM pg_rewrite r
            JOIN pg_depend d ON d.objid = r.oid AND d.classid = 'pg_rewrite'::regclass AND d.refclassid = 'pg_class'::regclass
            JOIN pg_class t ON t.oid = d.refobjid JOIN pg_namespace tn ON tn.oid = t.relnamespace
            WHERE r.ev_class = :oid AND t.oid <> :oid ORDER BY 1
            """, params))
    if "Dependents" in titles:
        sections.append(section(conn, "Dependents", """
            SELECT DISTINCT format('%I.%I', vn.nspname, v.relname) AS "Object",
                   CASE v.relkind WHEN 'v' THEN 'view' WHEN 'm' THEN 'materialized view' ELSE v.relkind::text END AS "Kind"
            FROM pg_depend d JOIN pg_rewrite r ON r.oid = d.objid
            JOIN pg_class v ON v.oid = r.ev_class JOIN pg_namespace vn ON vn.oid = v.relnamespace
            WHERE d.classid = 'pg_rewrite'::regclass AND d.refclassid = 'pg_class'::regclass
              AND d.refobjid = :oid AND v.oid <> :oid
            ORDER BY 1
            """, params))

    if relkind in ("v", "m"):
        ddl = _view_ddl(conn, info, relkind)
    else:
        ddl = _table_ddl(conn, info)
    return ObjectDetails(properties=properties, sections=sections, ddl=ddl)


def _fk_columns(keys: str, relid: str) -> str:
    return f"""(SELECT string_agg(quote_ident(a.attname), ', ' ORDER BY k.ord)
               FROM unnest({keys}) WITH ORDINALITY AS k(attnum, ord)
               JOIN pg_attribute a ON a.attrelid = {relid} AND a.attnum = k.attnum)"""


def _decode_trigger_types(columns: List[str], rows: List[tuple]) -> Tuple[List[str], List[tuple]]:
    """Replace pg_trigger.tgtype (a bit mask) with readable Timing/Events/Level columns."""
    idx = columns.index("tgtype")
    out_columns = columns[:idx] + ["Timing", "Events", "Level"] + columns[idx + 1:]
    out_rows = []
    for row in rows:
        timing, events, level = describe_tgtype(row[idx])
        out_rows.append(row[:idx] + (timing, events, level) + row[idx + 1:])
    return out_columns, out_rows


def describe_tgtype(tgtype: int) -> Tuple[str, str, str]:
    level = "ROW" if tgtype & 1 else "STATEMENT"
    timing = "INSTEAD OF" if tgtype & 64 else ("BEFORE" if tgtype & 2 else "AFTER")
    events = [name for bit, name in ((4, "INSERT"), (16, "UPDATE"), (8, "DELETE"), (32, "TRUNCATE")) if tgtype & bit]
    return timing, " OR ".join(events), level


def _acl_section(conn, catalog: str, acl_column: str, owner_column: str, acl_kind: str, oid: int) -> DetailSection:
    return section(conn, "Grants", f"""
        SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS "Grantee",
               a.privilege_type AS "Privilege",
               CASE WHEN a.is_grantable THEN 'Yes' ELSE 'No' END AS "Grantable",
               pg_get_userbyid(a.grantor) AS "Grantor"
        FROM {catalog} o, aclexplode(COALESCE(o.{acl_column}, acldefault('{acl_kind}', o.{owner_column}))) AS a
        WHERE o.oid = :oid ORDER BY 1, 2
        """, {"oid": oid})


def _table_ddl(conn, info: dict) -> str:
    oid = info["oid"]
    qualified = info["qualified"]
    relkind = info["relkind"]
    columns = fetch_all(conn, """
        SELECT format('%I', a.attname) AS name, format_type(a.atttypid, a.atttypmod) AS type,
               a.attnotnull AS notnull, a.attidentity AS identity, a.attgenerated AS generated,
               pg_get_expr(ad.adbin, ad.adrelid) AS default_expr, a.attislocal AS islocal,
               CASE WHEN a.attcollation <> t.typcollation AND co.collname IS NOT NULL
                    THEN format('%I', co.collname) END AS collation,
               col_description(a.attrelid, a.attnum) AS comment
        FROM pg_attribute a JOIN pg_type t ON t.oid = a.atttypid
        LEFT JOIN pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
        LEFT JOIN pg_collation co ON co.oid = a.attcollation
        WHERE a.attrelid = :oid AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum
        """, {"oid": oid})
    constraints = fetch_all(conn, """
        SELECT format('%I', conname) AS name, pg_get_constraintdef(oid, true) AS def, contype
        FROM pg_constraint WHERE conrelid = :oid AND contype NOT IN ('n', 't') AND conislocal
        ORDER BY CASE contype WHEN 'p' THEN 0 WHEN 'u' THEN 1 WHEN 'c' THEN 2 WHEN 'x' THEN 3 ELSE 4 END, conname
        """, {"oid": oid})

    statements = []
    if info["relispartition"]:
        statements.append(f"CREATE TABLE {qualified} PARTITION OF {info['parents']}\n    {info['partbound']};")
    else:
        lines = []
        for col in columns:
            if not col["islocal"]:
                continue  # inherited from a parent - declared there
            line = f"    {col['name']} {col['type']}"
            if col["collation"]:
                line += f" COLLATE {col['collation']}"
            if col["generated"] == "s":
                line += f" GENERATED ALWAYS AS ({col['default_expr']}) STORED"
            elif col["identity"] in ("a", "d"):
                line += " GENERATED ALWAYS AS IDENTITY" if col["identity"] == "a" else " GENERATED BY DEFAULT AS IDENTITY"
            elif col["default_expr"] is not None:
                line += f" DEFAULT {col['default_expr']}"
            if col["notnull"]:
                line += " NOT NULL"
            lines.append(line)
        for con in constraints:
            lines.append(f"    CONSTRAINT {con['name']} {con['def']}")
        unlogged = "UNLOGGED " if info["relpersistence"] == "u" else ""
        foreign = "FOREIGN " if relkind == "f" else ""
        statement = f"CREATE {unlogged}{foreign}TABLE {qualified} (\n" + ",\n".join(lines) + "\n)"
        if info["parents"]:
            statement += f"\nINHERITS ({info['parents']})"
        if info["partkey"]:
            statement += f"\nPARTITION BY {info['partkey']}"
        if relkind == "f":
            foreign_row = fetch_one(conn, """
                SELECT format('%I', s.srvname) AS server,
                       (SELECT string_agg(format('%I %L', split_part(o, '=', 1), substr(o, strpos(o, '=') + 1)), ', ')
                          FROM unnest(ft.ftoptions) AS o) AS options
                FROM pg_foreign_table ft JOIN pg_foreign_server s ON s.oid = ft.ftserver WHERE ft.ftrelid = :oid
                """, {"oid": oid})
            if foreign_row:
                statement += f"\nSERVER {foreign_row['server']}"
                if foreign_row["options"]:
                    statement += f"\nOPTIONS ({foreign_row['options']})"
        if info["options"]:
            statement += f"\nWITH ({', '.join(info['options'])})"
        statements.append(statement + ";")

    if info["relispartition"]:
        # Constraints declared on the partition itself (not inherited).
        for con in constraints:
            statements.append(f"ALTER TABLE {qualified} ADD CONSTRAINT {con['name']} {con['def']};")

    statements.append(f"ALTER TABLE {qualified} OWNER TO {_quote(info['owner'])};")
    statements += _index_statements(conn, oid)
    for row in fetch_all(conn, "SELECT pg_get_triggerdef(oid, true) AS def FROM pg_trigger WHERE tgrelid = :oid AND NOT tgisinternal ORDER BY tgname", {"oid": oid}):
        statements.append(row["def"] + ";")
    if info["relrowsecurity"]:
        statements.append(f"ALTER TABLE {qualified} ENABLE ROW LEVEL SECURITY;")
    if info["relforcerowsecurity"]:
        statements.append(f"ALTER TABLE {qualified} FORCE ROW LEVEL SECURITY;")
    for pol in fetch_all(conn, """
        SELECT format('%I', pol.polname) AS name, pol.polpermissive AS permissive,
               CASE pol.polcmd WHEN 'r' THEN 'SELECT' WHEN 'a' THEN 'INSERT' WHEN 'w' THEN 'UPDATE'
                    WHEN 'd' THEN 'DELETE' ELSE 'ALL' END AS cmd,
               CASE WHEN pol.polroles = '{0}' THEN 'PUBLIC'
                    ELSE (SELECT string_agg(quote_ident(r.rolname), ', ') FROM pg_roles r WHERE r.oid = ANY (pol.polroles)) END AS roles,
               pg_get_expr(pol.polqual, pol.polrelid, true) AS qual,
               pg_get_expr(pol.polwithcheck, pol.polrelid, true) AS withcheck
        FROM pg_policy pol WHERE pol.polrelid = :oid ORDER BY pol.polname
        """, {"oid": oid}):
        stmt = f"CREATE POLICY {pol['name']} ON {qualified}"
        if not pol["permissive"]:
            stmt += " AS RESTRICTIVE"
        stmt += f" FOR {pol['cmd']} TO {pol['roles']}"
        if pol["qual"]:
            stmt += f" USING ({pol['qual']})"
        if pol["withcheck"]:
            stmt += f" WITH CHECK ({pol['withcheck']})"
        statements.append(stmt + ";")
    statements += _comment_statements(conn, "FOREIGN TABLE" if relkind == "f" else "TABLE", qualified, info["comment"], columns)
    return "\n\n".join(statements)


def _view_ddl(conn, info: dict, relkind: str) -> str:
    oid = info["oid"]
    qualified = info["qualified"]
    definition = fetch_required(conn, "SELECT pg_get_viewdef(CAST(:oid AS oid), true) AS def", {"oid": oid})["def"]
    definition = (definition or "").rstrip().rstrip(";")
    if relkind == "m":
        with_opts = f"\nWITH ({', '.join(info['options'])})" if info["options"] else ""
        statements = [
            f"CREATE MATERIALIZED VIEW {qualified}{with_opts} AS\n{definition}\nWITH {'DATA' if info['populated'] else 'NO DATA'};"
        ]
        object_type = "MATERIALIZED VIEW"
    else:
        with_opts = f" WITH ({', '.join(info['options'])})" if info["options"] else ""
        statements = [f"CREATE OR REPLACE VIEW {qualified}{with_opts} AS\n{definition};"]
        object_type = "VIEW"
    statements.append(f"ALTER {object_type} {qualified} OWNER TO {_quote(info['owner'])};")
    if relkind == "m":
        statements += _index_statements(conn, oid)
    else:
        for row in fetch_all(conn, "SELECT pg_get_triggerdef(oid, true) AS def FROM pg_trigger WHERE tgrelid = :oid AND NOT tgisinternal ORDER BY tgname", {"oid": oid}):
            statements.append(row["def"] + ";")
    columns = fetch_all(conn, """
        SELECT format('%I', attname) AS name, col_description(attrelid, attnum) AS comment
        FROM pg_attribute WHERE attrelid = :oid AND attnum > 0 AND NOT attisdropped ORDER BY attnum
        """, {"oid": oid})
    statements += _comment_statements(conn, object_type, qualified, info["comment"], columns)
    return "\n\n".join(statements)


def _index_statements(conn, oid: int) -> List[str]:
    rows = fetch_all(conn, """
        SELECT pg_get_indexdef(ix.indexrelid) AS def
        FROM pg_index ix JOIN pg_class i ON i.oid = ix.indexrelid
        WHERE ix.indrelid = :oid
          AND NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = ix.indexrelid AND con.conrelid = ix.indrelid)
        ORDER BY i.relname
        """, {"oid": oid})
    return [row["def"] + ";" for row in rows]


def _comment_statements(conn, object_type: str, qualified: str, comment: Optional[str], columns: List[dict]) -> List[str]:
    statements = []
    if comment:
        statements.append(f"COMMENT ON {object_type} {qualified} IS {_literal(comment)};")
    for col in columns:
        if col.get("comment"):
            statements.append(f"COMMENT ON COLUMN {qualified}.{col['name']} IS {_literal(col['comment'])};")
    return statements


def _routine_details(conn, obj: DbObject) -> ObjectDetails:
    info = fetch_one(conn, """
        SELECT p.oid, pg_get_function_arguments(p.oid) AS args, pg_get_function_result(p.oid) AS result,
               l.lanname AS language, p.provolatile AS volatility, p.proisstrict AS strict, p.prosecdef AS secdef,
               p.proparallel AS parallel, p.procost AS cost, p.prorows AS rows, p.proleakproof AS leakproof,
               p.prokind AS prokind, p.proretset AS retset, p.proconfig AS config,
               pg_get_userbyid(p.proowner) AS owner, obj_description(p.oid, 'pg_proc') AS comment,
               format('%I.%I(%s)', n.nspname, p.proname, pg_get_function_identity_arguments(p.oid)) AS qualified
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
        WHERE n.nspname = :s AND p.proname = :n AND pg_get_function_identity_arguments(p.oid) = :sig
        """, {"s": obj.schema, "n": obj.name, "sig": obj.signature or ""})
    if info is None:
        raise LookupError(f"{obj.schema}.{obj.display} not found.")
    volatility = {"i": "IMMUTABLE", "s": "STABLE", "v": "VOLATILE"}.get(info["volatility"], info["volatility"])
    parallel = {"s": "SAFE", "r": "RESTRICTED", "u": "UNSAFE"}.get(info["parallel"], info["parallel"])
    kind = {"f": "function", "p": "procedure", "w": "window function", "a": "aggregate"}.get(info["prokind"], info["prokind"])
    properties = [
        ("Name", obj.name),
        ("Schema", obj.schema),
        ("Kind", kind),
        ("Arguments", info["args"] or "(none)"),
    ]
    if info["prokind"] != "p":
        properties.append(("Returns", info["result"] or ""))
    properties += [
        ("Language", info["language"]),
        ("Owner", info["owner"]),
        ("Security", "DEFINER" if info["secdef"] else "INVOKER"),
    ]
    if info["prokind"] != "p":
        properties += [
            ("Volatility", volatility),
            ("Strict (returns NULL on NULL input)", yes_no(info["strict"])),
            ("Parallel", parallel),
            ("Leakproof", yes_no(info["leakproof"])),
            ("Estimated cost", fmt(info["cost"])),
        ]
        if info["retset"]:
            properties.append(("Estimated rows", fmt(info["rows"])))
    if info["config"]:
        properties.append(("SET options", ", ".join(info["config"])))
    properties.append(("Comment", info["comment"] or ""))

    try:
        ddl = fetch_required(conn, "SELECT pg_get_functiondef(CAST(:oid AS oid)) AS def", {"oid": info["oid"]})["def"].rstrip()
        ddl += ";"
    except Exception as exc:  # noqa: BLE001 - e.g. an aggregate; show why instead of failing
        ddl = f"-- Could not generate the definition: {exc}"
    object_type = "PROCEDURE" if info["prokind"] == "p" else "FUNCTION"
    ddl += f"\n\nALTER {object_type} {info['qualified']} OWNER TO {_quote(info['owner'])};"
    if info["comment"]:
        ddl += f"\n\nCOMMENT ON {object_type} {info['qualified']} IS {_literal(info['comment'])};"
    sections = [_acl_section(conn, "pg_proc", "proacl", "proowner", "f", info["oid"])]
    return ObjectDetails(properties=properties, sections=sections, ddl=ddl)


def _sequence_details(conn, obj: DbObject) -> ObjectDetails:
    info = fetch_one(conn, """
        SELECT c.oid, format_type(s.seqtypid, NULL) AS data_type, s.seqstart AS start, s.seqincrement AS increment,
               s.seqmin AS min, s.seqmax AS max, s.seqcache AS cache, s.seqcycle AS cycle,
               pg_get_userbyid(c.relowner) AS owner, obj_description(c.oid, 'pg_class') AS comment,
               format('%I.%I', n.nspname, c.relname) AS qualified,
               (SELECT format('%I.%I.%I', dn.nspname, dc.relname, da.attname)
                  FROM pg_depend d JOIN pg_class dc ON dc.oid = d.refobjid
                  JOIN pg_namespace dn ON dn.oid = dc.relnamespace
                  JOIN pg_attribute da ON da.attrelid = d.refobjid AND da.attnum = d.refobjsubid
                 WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                   AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i') LIMIT 1) AS owned_by,
               (SELECT d.deptype FROM pg_depend d
                 WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                   AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i') LIMIT 1) AS deptype,
               (SELECT ps.last_value FROM pg_sequences ps
                 WHERE ps.schemaname = n.nspname AND ps.sequencename = c.relname) AS last_value
        FROM pg_sequence s JOIN pg_class c ON c.oid = s.seqrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = :s AND c.relname = :n
        """, {"s": obj.schema, "n": obj.name})
    if info is None:
        raise LookupError(f"Sequence {obj.schema}.{obj.name} not found.")
    owned = info["owned_by"] or ""
    if owned and info["deptype"] == "i":
        owned += " (identity column)"
    properties = [
        ("Name", obj.name),
        ("Schema", obj.schema),
        ("Data type", info["data_type"]),
        ("Start", fmt(info["start"])),
        ("Increment", fmt(info["increment"])),
        ("Minimum", fmt(info["min"])),
        ("Maximum", fmt(info["max"])),
        ("Cache", fmt(info["cache"])),
        ("Cycle", yes_no(info["cycle"])),
        ("Last value", fmt(info["last_value"]) if info["last_value"] is not None else "(not used yet, or no privilege to read it)"),
        ("Owned by", owned),
        ("Owner", info["owner"]),
        ("Comment", info["comment"] or ""),
    ]
    statements = []
    if info["deptype"] == "i":
        statements.append(
            f"-- This sequence backs the identity column {info['owned_by']};\n"
            "-- it is created and dropped together with that column."
        )
    statements.append(
        f"CREATE SEQUENCE {info['qualified']}\n    AS {info['data_type']}\n    INCREMENT BY {info['increment']}\n"
        f"    MINVALUE {info['min']}\n    MAXVALUE {info['max']}\n    START WITH {info['start']}\n"
        f"    CACHE {info['cache']}\n    {'CYCLE' if info['cycle'] else 'NO CYCLE'};"
    )
    if info["owned_by"] and info["deptype"] == "a":
        statements.append(f"ALTER SEQUENCE {info['qualified']} OWNED BY {info['owned_by']};")
    statements.append(f"ALTER SEQUENCE {info['qualified']} OWNER TO {_quote(info['owner'])};")
    if info["comment"]:
        statements.append(f"COMMENT ON SEQUENCE {info['qualified']} IS {_literal(info['comment'])};")
    sections = [_acl_section(conn, "pg_class", "relacl", "relowner", "s", info["oid"])]
    return ObjectDetails(properties=properties, sections=sections, ddl="\n\n".join(statements))


def _type_details(conn, obj: DbObject) -> ObjectDetails:
    info = fetch_one(conn, """
        SELECT t.oid, t.typtype, t.typrelid, t.typnotnull AS notnull, t.typdefault AS default_value,
               format_type(t.typbasetype, t.typtypmod) AS basetype,
               pg_get_userbyid(t.typowner) AS owner, obj_description(t.oid, 'pg_type') AS comment,
               format('%I.%I', n.nspname, t.typname) AS qualified
        FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE n.nspname = :s AND t.typname = :n
        """, {"s": obj.schema, "n": obj.name})
    if info is None:
        raise LookupError(f"Type {obj.schema}.{obj.name} not found.")
    typtype = info["typtype"]
    qualified = info["qualified"]
    kind = {"e": "enum", "d": "domain", "c": "composite", "r": "range"}.get(typtype, typtype)
    properties = [("Name", obj.name), ("Schema", obj.schema), ("Kind", kind), ("Owner", info["owner"])]
    statements = []
    if typtype == "e":
        members = section(conn, "Members", """
            SELECT row_number() OVER (ORDER BY enumsortorder) AS "#", enumlabel AS "Value"
            FROM pg_enum WHERE enumtypid = :oid ORDER BY enumsortorder
            """, {"oid": info["oid"]})
        labels = ", ".join(_literal(row[1]) for row in members.rows)
        statements.append(f"CREATE TYPE {qualified} AS ENUM ({labels});")
        properties.append(("Values", str(len(members.rows))))
    elif typtype == "c":
        members = section(conn, "Members", """
            SELECT a.attnum AS "#", a.attname AS "Attribute", format_type(a.atttypid, a.atttypmod) AS "Type"
            FROM pg_attribute a WHERE a.attrelid = :rel AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum
            """, {"rel": info["typrelid"]})
        attrs = ",\n".join(f"    {_quote(row[1])} {row[2]}" for row in members.rows)
        statements.append(f"CREATE TYPE {qualified} AS (\n{attrs}\n);")
    elif typtype == "d":
        members = section(conn, "Members", """
            SELECT conname AS "Constraint", pg_get_constraintdef(oid, true) AS "Definition"
            FROM pg_constraint WHERE contypid = :oid ORDER BY conname
            """, {"oid": info["oid"]})
        properties += [
            ("Base type", info["basetype"]),
            ("Not null", yes_no(info["notnull"])),
            ("Default", info["default_value"] or ""),
        ]
        stmt = f"CREATE DOMAIN {qualified} AS {info['basetype']}"
        if info["default_value"]:
            stmt += f"\n    DEFAULT {info['default_value']}"
        if info["notnull"]:
            stmt += "\n    NOT NULL"
        for row in members.rows:
            if row[1] != "NOT NULL":  # Postgres 18 also lists NOT NULL as a constraint - already declared above
                stmt += f"\n    CONSTRAINT {_quote(row[0])} {row[1]}"
        statements.append(stmt + ";")
    elif typtype == "r":
        members = section(conn, "Members", """
            SELECT format_type(r.rngsubtype, NULL) AS "Subtype", opc.opcname AS "Operator class",
                   co.collname AS "Collation", NULLIF(r.rngcanonical::text, '-') AS "Canonical function",
                   NULLIF(r.rngsubdiff::text, '-') AS "Subtype diff function",
                   format_type(r.rngmultitypid, NULL) AS "Multirange type"
            FROM pg_range r LEFT JOIN pg_opclass opc ON opc.oid = r.rngsubopc
            LEFT JOIN pg_collation co ON co.oid = r.rngcollation
            WHERE r.rngtypid = :oid
            """, {"oid": info["oid"]})
        subtype = members.rows[0][0] if members.rows else "?"
        properties.append(("Subtype", subtype))
        statements.append(f"CREATE TYPE {qualified} AS RANGE (SUBTYPE = {subtype});")
    else:
        members = DetailSection("Members", [], [])
    properties.append(("Comment", info["comment"] or ""))
    statements.append(f"ALTER {'DOMAIN' if typtype == 'd' else 'TYPE'} {qualified} OWNER TO {_quote(info['owner'])};")
    if info["comment"]:
        statements.append(f"COMMENT ON {'DOMAIN' if typtype == 'd' else 'TYPE'} {qualified} IS {_literal(info['comment'])};")
    return ObjectDetails(properties=properties, sections=[members], ddl="\n\n".join(statements))


def _trigger_details(conn, obj: DbObject) -> ObjectDetails:
    info = fetch_one(conn, """
        SELECT t.oid, t.tgtype, t.tgenabled, t.tgfoid, t.tgconstraint <> 0 AS is_constraint,
               t.tgdeferrable AS deferrable, t.tginitdeferred AS initdeferred,
               pg_get_triggerdef(t.oid, true) AS def, format('%I.%I', pn.nspname, p.proname) AS function,
               format('%I.%I', n.nspname, c.relname) AS qualified_table,
               obj_description(t.oid, 'pg_trigger') AS comment
        FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_proc p ON p.oid = t.tgfoid JOIN pg_namespace pn ON pn.oid = p.pronamespace
        WHERE n.nspname = :s AND c.relname = :t AND t.tgname = :n
        """, {"s": obj.schema, "t": obj.parent, "n": obj.name})
    if info is None:
        raise LookupError(f"Trigger {obj.name} on {obj.schema}.{obj.parent} not found.")
    timing, events, level = describe_tgtype(info["tgtype"])
    enabled = {"O": "Enabled", "D": "Disabled", "R": "Replica only", "A": "Always"}.get(info["tgenabled"], info["tgenabled"])
    properties = [
        ("Name", obj.name),
        ("Table", info["qualified_table"]),
        ("Timing", timing),
        ("Events", events),
        ("Level", f"FOR EACH {level}"),
        ("Enabled", enabled),
        ("Function", info["function"]),
        ("Constraint trigger", yes_no(info["is_constraint"])),
    ]
    if info["is_constraint"]:
        properties.append(("Deferrable", "No" if not info["deferrable"] else ("Initially deferred" if info["initdeferred"] else "Initially immediate")))
    properties.append(("Comment", info["comment"] or ""))
    ddl = info["def"] + ";"
    try:
        function_def = fetch_required(conn, "SELECT pg_get_functiondef(CAST(:oid AS oid)) AS def", {"oid": info["tgfoid"]})["def"]
        ddl += "\n\n-- Trigger function:\n" + function_def.rstrip() + ";"
    except Exception:  # noqa: BLE001 - the trigger's own statement is still useful on its own
        pass
    return ObjectDetails(properties=properties, sections=[], ddl=ddl)


# ----------------------------------------------------------------------
# Server views
# ----------------------------------------------------------------------
def get_server_view(conn, key: str) -> QueryResult:
    if key == "overview":
        row = fetch_required(conn, """
            SELECT version() AS version, current_setting('server_version') AS server_version,
                   current_database() AS database, current_user AS current_user, session_user AS session_user,
                   inet_server_addr()::text AS server_address, inet_server_port() AS server_port,
                   pg_postmaster_start_time() AS started, date_trunc('second', now() - pg_postmaster_start_time())::text AS uptime,
                   pg_is_in_recovery() AS in_recovery,
                   pg_size_pretty(pg_database_size(current_database())) AS database_size,
                   pg_encoding_to_char(d.encoding) AS encoding, d.datcollate AS collate, d.datctype AS ctype,
                   pg_get_userbyid(d.datdba) AS owner,
                   current_setting('TimeZone') AS timezone, current_setting('max_connections') AS max_connections,
                   (SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()) AS connections,
                   current_setting('search_path') AS search_path,
                   current_setting('default_transaction_read_only') AS read_only
            FROM pg_database d WHERE d.datname = current_database()
            """)
        return pivot([
            ("Version", row["version"]),
            ("Server version", row["server_version"]),
            ("Database", row["database"]),
            ("Database owner", row["owner"]),
            ("Database size", row["database_size"]),
            ("Encoding", row["encoding"]),
            ("Collation / Ctype", f"{row['collate']} / {row['ctype']}"),
            ("Connected as (current / session user)", f"{row['current_user']} / {row['session_user']}"),
            ("Server address", f"{row['server_address'] or '(unix socket)'}:{row['server_port'] or ''}"),
            ("Started", row["started"]),
            ("Uptime", row["uptime"]),
            ("Standby (in recovery)", row["in_recovery"]),
            ("Time zone", row["timezone"]),
            ("Connections to this database / max_connections", f"{row['connections']} / {row['max_connections']}"),
            ("search_path", row["search_path"]),
            ("Default transaction read only", row["read_only"]),
        ])
    if key == "settings":
        return fetch_result(conn, """
            SELECT name AS "Name", setting AS "Value", unit AS "Unit", category AS "Category",
                   short_desc AS "Description", context AS "Context", vartype AS "Type", source AS "Source",
                   boot_val AS "Default", reset_val AS "Reset Value",
                   CASE WHEN pending_restart THEN 'Yes' ELSE '' END AS "Pending Restart"
            FROM pg_settings ORDER BY category, name
            """)
    if key == "roles":
        return fetch_result(conn, """
            SELECT r.rolname AS "Role", r.rolcanlogin AS "Can Login", r.rolsuper AS "Superuser",
                   r.rolcreatedb AS "Create DB", r.rolcreaterole AS "Create Role", r.rolinherit AS "Inherit",
                   r.rolreplication AS "Replication", r.rolbypassrls AS "Bypass RLS",
                   CASE WHEN r.rolconnlimit < 0 THEN 'unlimited' ELSE r.rolconnlimit::text END AS "Connection Limit",
                   r.rolvaliduntil AS "Valid Until",
                   ARRAY(SELECT b.rolname FROM pg_auth_members m JOIN pg_roles b ON b.oid = m.roleid
                          WHERE m.member = r.oid ORDER BY 1)::text AS "Member Of",
                   r.rolconfig::text AS "Settings"
            FROM pg_roles r
            WHERE r.rolname NOT LIKE 'pg\\_%' OR r.rolname = current_user
            ORDER BY r.rolname
            """)
    if key == "role_members":
        return fetch_result(conn, """
            SELECT r.rolname AS "Role", m.rolname AS "Member", g.rolname AS "Grantor",
                   am.admin_option AS "Admin Option"
            FROM pg_auth_members am JOIN pg_roles r ON r.oid = am.roleid
            JOIN pg_roles m ON m.oid = am.member LEFT JOIN pg_roles g ON g.oid = am.grantor
            ORDER BY 1, 2
            """)
    if key == "privileges":
        return fetch_result(conn, f"""
            SELECT 'database' AS "Object Type", d.datname AS "Object",
                   CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS "Grantee",
                   a.privilege_type AS "Privilege", a.is_grantable AS "Grantable", pg_get_userbyid(a.grantor) AS "Grantor"
            FROM pg_database d, aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba))) a
            WHERE d.datname = current_database()
            UNION ALL
            SELECT 'schema', n.nspname,
                   CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
                   a.privilege_type, a.is_grantable, pg_get_userbyid(a.grantor)
            FROM pg_namespace n, aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) a
            WHERE {_SYSTEM_SCHEMA_FILTER}
            ORDER BY 1, 2, 3, 4
            """)
    if key == "default_privileges":
        return fetch_result(conn, """
            SELECT pg_get_userbyid(d.defaclrole) AS "For Objects Created By",
                   COALESCE(n.nspname, '(all schemas)') AS "In Schema",
                   CASE d.defaclobjtype WHEN 'r' THEN 'tables' WHEN 'S' THEN 'sequences' WHEN 'f' THEN 'functions'
                        WHEN 'T' THEN 'types' WHEN 'n' THEN 'schemas' ELSE d.defaclobjtype::text END AS "Object Type",
                   CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END AS "Grantee",
                   a.privilege_type AS "Privilege", a.is_grantable AS "Grantable"
            FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace,
                 aclexplode(d.defaclacl) a
            ORDER BY 1, 2, 3, 4, 5
            """)
    if key == "extensions":
        return fetch_result(conn, """
            SELECT e.extname AS "Extension", e.extversion AS "Version", av.default_version AS "Latest Available",
                   n.nspname AS "Schema", pg_get_userbyid(e.extowner) AS "Owner",
                   e.extrelocatable AS "Relocatable", av.comment AS "Description"
            FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace
            LEFT JOIN pg_available_extensions av ON av.name = e.extname
            ORDER BY e.extname
            """)
    if key == "tablespaces":
        return fetch_result(conn, """
            SELECT t.spcname AS "Tablespace", pg_get_userbyid(t.spcowner) AS "Owner",
                   NULLIF(pg_tablespace_location(t.oid), '') AS "Location",
                   CASE WHEN has_tablespace_privilege(t.oid, 'CREATE') OR pg_has_role('pg_read_all_stats', 'MEMBER')
                        THEN pg_size_pretty(pg_tablespace_size(t.oid)) ELSE '(no privilege)' END AS "Size",
                   t.spcoptions::text AS "Options"
            FROM pg_tablespace t ORDER BY t.spcname
            """)
    if key == "event_triggers":
        return fetch_result(conn, """
            SELECT e.evtname AS "Name", e.evtevent AS "Event", e.evtfoid::regproc::text AS "Function",
                   CASE e.evtenabled WHEN 'O' THEN 'Enabled' WHEN 'D' THEN 'Disabled' WHEN 'R' THEN 'Replica only'
                        WHEN 'A' THEN 'Always' END AS "Enabled",
                   e.evttags::text AS "Tags", pg_get_userbyid(e.evtowner) AS "Owner"
            FROM pg_event_trigger e ORDER BY e.evtname
            """)
    if key == "foreign_servers":
        return fetch_result(conn, """
            SELECT s.srvname AS "Server", w.fdwname AS "Wrapper", s.srvtype AS "Type", s.srvversion AS "Version",
                   s.srvoptions::text AS "Options", pg_get_userbyid(s.srvowner) AS "Owner"
            FROM pg_foreign_server s JOIN pg_foreign_data_wrapper w ON w.oid = s.srvfdw ORDER BY s.srvname
            """)
    if key == "publications":
        return fetch_result(conn, """
            SELECT p.pubname AS "Publication", pg_get_userbyid(p.pubowner) AS "Owner",
                   p.puballtables AS "All Tables", p.pubinsert AS "Insert", p.pubupdate AS "Update",
                   p.pubdelete AS "Delete", p.pubtruncate AS "Truncate",
                   (SELECT string_agg(format('%I.%I', pt.schemaname, pt.tablename), ', ')
                      FROM pg_publication_tables pt WHERE pt.pubname = p.pubname) AS "Tables"
            FROM pg_publication p ORDER BY p.pubname
            """)
    if key == "sessions":
        return fetch_result(conn, """
            SELECT pid AS "PID", usename AS "User", application_name AS "Application",
                   client_addr::text AS "Client", backend_type AS "Backend Type", state AS "State",
                   wait_event_type AS "Wait Type", wait_event AS "Wait Event",
                   pg_blocking_pids(pid)::text AS "Blocked By",
                   date_trunc('second', now() - xact_start)::text AS "Transaction Age",
                   date_trunc('second', now() - query_start)::text AS "Query Age",
                   backend_start AS "Connected At", query AS "Query",
                   CASE WHEN pid = pg_backend_pid() THEN 'this viewer' ELSE '' END AS "Note"
            FROM pg_stat_activity
            WHERE datname = current_database()
            ORDER BY state = 'idle', query_start NULLS LAST
            """)
    if key == "locks":
        return fetch_result(conn, """
            SELECT l.pid AS "PID", a.usename AS "User", l.locktype AS "Lock Type", l.mode AS "Mode",
                   l.granted AS "Granted",
                   CASE WHEN l.relation IS NOT NULL THEN l.relation::regclass::text END AS "Relation",
                   l.transactionid::text AS "Transaction", l.virtualxid AS "Virtual Xid",
                   pg_blocking_pids(l.pid)::text AS "Blocked By", a.state AS "State",
                   date_trunc('second', now() - a.query_start)::text AS "Query Age", a.query AS "Query"
            FROM pg_locks l LEFT JOIN pg_stat_activity a ON a.pid = l.pid
            WHERE l.pid <> pg_backend_pid()
              AND (l.database = (SELECT oid FROM pg_database WHERE datname = current_database()) OR l.database IS NULL)
            ORDER BY l.granted, l.pid
            """)
    if key == "database_stats":
        row = fetch_one(conn, "SELECT * FROM pg_stat_database WHERE datname = current_database()")
        if row is None:
            return pivot([])
        hits, reads = row.get("blks_hit") or 0, row.get("blks_read") or 0
        ratio = f"{100.0 * hits / (hits + reads):.2f} %" if hits + reads else ""
        labels = [
            ("numbackends", "Connections"), ("xact_commit", "Commits"), ("xact_rollback", "Rollbacks"),
            ("blks_read", "Blocks read (disk)"), ("blks_hit", "Blocks hit (cache)"),
            ("tup_returned", "Rows returned"), ("tup_fetched", "Rows fetched"), ("tup_inserted", "Rows inserted"),
            ("tup_updated", "Rows updated"), ("tup_deleted", "Rows deleted"), ("conflicts", "Recovery conflicts"),
            ("temp_files", "Temp files"), ("temp_bytes", "Temp bytes"), ("deadlocks", "Deadlocks"),
            ("checksum_failures", "Checksum failures"), ("blk_read_time", "Block read time (ms)"),
            ("blk_write_time", "Block write time (ms)"), ("session_time", "Session time (ms)"),
            ("sessions", "Sessions"), ("sessions_abandoned", "Sessions abandoned"), ("sessions_fatal", "Sessions fatal"),
            ("sessions_killed", "Sessions killed"), ("stats_reset", "Statistics reset at"),
        ]
        values = [("Cache hit ratio", ratio)]
        values += [(label, row[column]) for column, label in labels if column in row]
        return pivot(values)
    if key == "table_stats":
        return fetch_result(conn, """
            SELECT s.schemaname AS "Schema", s.relname AS "Table",
                   pg_total_relation_size(s.relid) AS "Total Bytes",
                   pg_size_pretty(pg_total_relation_size(s.relid)) AS "Total Size",
                   s.n_live_tup AS "Live Rows", s.n_dead_tup AS "Dead Rows",
                   s.seq_scan AS "Seq Scans", s.seq_tup_read AS "Seq Rows Read", s.idx_scan AS "Index Scans",
                   s.n_tup_ins AS "Inserted", s.n_tup_upd AS "Updated", s.n_tup_del AS "Deleted",
                   s.last_vacuum AS "Last Vacuum", s.last_autovacuum AS "Last Autovacuum",
                   s.last_analyze AS "Last Analyze", s.last_autoanalyze AS "Last Autoanalyze"
            FROM pg_stat_user_tables s ORDER BY 3 DESC
            """)
    if key == "index_stats":
        return fetch_result(conn, """
            SELECT s.schemaname AS "Schema", s.relname AS "Table", s.indexrelname AS "Index",
                   pg_relation_size(s.indexrelid) AS "Bytes", pg_size_pretty(pg_relation_size(s.indexrelid)) AS "Size",
                   s.idx_scan AS "Scans", s.idx_tup_read AS "Entries Read", s.idx_tup_fetch AS "Rows Fetched",
                   i.indisunique AS "Unique", i.indisprimary AS "Primary"
            FROM pg_stat_user_indexes s JOIN pg_index i ON i.indexrelid = s.indexrelid
            ORDER BY 6, 4 DESC
            """)
    if key == "query_stats":
        installed = fetch_required(conn, "SELECT to_regclass('pg_stat_statements') IS NOT NULL AS ok")["ok"]
        if not installed:
            raise LookupError(
                "The pg_stat_statements extension is not installed in this database.\n\n"
                "It must be listed in shared_preload_libraries and created with "
                "CREATE EXTENSION pg_stat_statements; by an administrator."
            )
        return fetch_first_working(conn, [
            """
            SELECT s.calls AS "Calls", round(s.total_exec_time::numeric, 1) AS "Total ms",
                   round(s.mean_exec_time::numeric, 2) AS "Mean ms", round(s.max_exec_time::numeric, 2) AS "Max ms",
                   s.rows AS "Rows", s.shared_blks_hit AS "Blocks Hit", s.shared_blks_read AS "Blocks Read",
                   pg_get_userbyid(s.userid) AS "User", s.query AS "Query"
            FROM pg_stat_statements s
            WHERE s.dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
            ORDER BY s.total_exec_time DESC LIMIT 500
            """,
            """
            SELECT s.calls AS "Calls", round(s.total_time::numeric, 1) AS "Total ms",
                   round(s.mean_time::numeric, 2) AS "Mean ms", round(s.max_time::numeric, 2) AS "Max ms",
                   s.rows AS "Rows", s.shared_blks_hit AS "Blocks Hit", s.shared_blks_read AS "Blocks Read",
                   pg_get_userbyid(s.userid) AS "User", s.query AS "Query"
            FROM pg_stat_statements s
            WHERE s.dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
            ORDER BY s.total_time DESC LIMIT 500
            """,
        ])
    if key == "replication":
        return fetch_result(conn, """
            SELECT 'replica' AS "Kind", r.application_name AS "Name", r.client_addr::text AS "Address",
                   r.state AS "State", r.sync_state AS "Sync", r.sent_lsn::text AS "Sent LSN",
                   r.replay_lsn::text AS "Replay LSN", r.replay_lag::text AS "Replay Lag", NULL AS "Active"
            FROM pg_stat_replication r
            UNION ALL
            SELECT 'slot', s.slot_name, s.plugin, s.slot_type, s.database, s.restart_lsn::text,
                   s.confirmed_flush_lsn::text, NULL, s.active::text
            FROM pg_replication_slots s
            ORDER BY 1, 2
            """)
    raise ValueError(f"Unknown server view: {key}")


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"' if not identifier.isidentifier() or identifier.lower() != identifier else identifier


def _literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"
