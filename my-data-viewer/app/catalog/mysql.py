"""MySQL / MariaDB catalog reader (information_schema + SHOW statements).

A MySQL "database" is what other engines call a schema, and a datasource is
bound to exactly one, so the Objects tree shows only the connected
database (`DATABASE()`). Queries stick to what MySQL 8 and MariaDB 10.x
share; where they differ, `fetch_first_working` tries each flavour's
variant in turn.
"""

from typing import Dict, List, Tuple

from sqlalchemy.exc import DBAPIError

from ..models import DbObject, IndexColumnDetail, IndexDetails, IndexInfo, ObjectDetails, QueryResult, ServerView
from .common import fetch_all, fetch_first_working, fetch_one, fetch_required, fetch_result, fmt, human_bytes, pivot, section

OBJECT_KINDS = ("table", "view", "function", "procedure", "trigger", "event")

DETAIL_TABS: Dict[str, List[str]] = {
    "table": ["Constraints", "Foreign Keys", "Referenced By", "Triggers", "Partitions", "Grants"],
    "view": ["Dependencies", "Grants"],
    "function": ["Parameters"],
    "procedure": ["Parameters"],
    "trigger": [],
    "event": [],
}

SERVER_VIEWS = [
    ServerView("overview", "Overview", "Server version, uptime and the connected database's basics."),
    ServerView("variables", "Settings (Variables)", "Global system variables (SHOW GLOBAL VARIABLES)."),
    ServerView("users", "Users", "Accounts on the server (mysql.user - needs SELECT on the mysql schema)."),
    ServerView("role_edges", "Role Grants", "Which role is granted to which account (mysql.role_edges / roles_mapping)."),
    ServerView("privileges", "Privileges", "Global and per-database privileges visible to this user."),
    ServerView("my_grants", "Current User Grants", "SHOW GRANTS for the connected account."),
    ServerView("plugins", "Plugins", "Installed server plugins."),
    ServerView("engines", "Storage Engines", "Available storage engines and which one is the default."),
    ServerView("charsets", "Character Sets", "Available character sets and their default collations."),
    ServerView("sessions", "Sessions", "Client threads and what they are running (needs PROCESS to see other users').", live=True),
    ServerView("transactions", "Transactions", "Running InnoDB transactions (information_schema.INNODB_TRX, needs PROCESS).", live=True),
    ServerView("locks", "Locks", "InnoDB data locks (performance_schema.data_locks, MySQL 8).", live=True),
    ServerView("status", "Status Counters", "Global status counters (SHOW GLOBAL STATUS).", live=True),
    ServerView("table_stats", "Table Statistics", "Per-table engine, row estimate and sizes in this database.", live=True),
    ServerView("replication", "Replication", "Replica status (SHOW REPLICA STATUS, needs REPLICATION CLIENT).", live=True),
]


def quote(identifier: str) -> str:
    return "`" + identifier.replace("`", "``") + "`"


def _qualified(schema: str, name: str) -> str:
    return f"{quote(schema)}.{quote(name)}"


# ----------------------------------------------------------------------
# Navigation
# ----------------------------------------------------------------------
def list_schemas(conn, include_system: bool) -> Tuple[List[str], str]:
    database = fetch_required(conn, "SELECT DATABASE() AS db")["db"]
    if not database:
        raise ValueError("This MySQL datasource has no database selected - add one to its URL or Database field.")
    return [database], database


def list_objects(conn, schema: str) -> Dict[str, List[DbObject]]:
    objects: Dict[str, List[DbObject]] = {kind: [] for kind in OBJECT_KINDS}
    for row in fetch_all(conn, """
        SELECT TABLE_NAME AS name, TABLE_TYPE AS type FROM information_schema.TABLES
        WHERE TABLE_SCHEMA = :s ORDER BY TABLE_NAME
        """, {"s": schema}):
        kind = "view" if row["type"] == "VIEW" else "table"
        objects[kind].append(DbObject(kind=kind, schema=schema, name=row["name"]))
    for row in fetch_all(conn, """
        SELECT ROUTINE_NAME AS name, ROUTINE_TYPE AS type FROM information_schema.ROUTINES
        WHERE ROUTINE_SCHEMA = :s ORDER BY ROUTINE_NAME
        """, {"s": schema}):
        kind = "procedure" if row["type"] == "PROCEDURE" else "function"
        objects[kind].append(DbObject(kind=kind, schema=schema, name=row["name"]))
    for row in fetch_all(conn, """
        SELECT TRIGGER_NAME AS name, EVENT_OBJECT_TABLE AS tbl FROM information_schema.TRIGGERS
        WHERE TRIGGER_SCHEMA = :s ORDER BY TRIGGER_NAME
        """, {"s": schema}):
        objects["trigger"].append(DbObject(kind="trigger", schema=schema, name=row["name"], parent=row["tbl"]))
    for row in fetch_all(conn, """
        SELECT EVENT_NAME AS name FROM information_schema.EVENTS WHERE EVENT_SCHEMA = :s ORDER BY EVENT_NAME
        """, {"s": schema}):
        objects["event"].append(DbObject(kind="event", schema=schema, name=row["name"]))
    return objects


# ----------------------------------------------------------------------
# Indexes (the Indexes tab) - SQLAlchemy's reflection leaves out PRIMARY
# ----------------------------------------------------------------------
def list_indexes(conn, schema: str, table: str) -> List[IndexInfo]:
    rows = _statistics(conn, schema, table)
    indexes: Dict[str, IndexInfo] = {}
    for row in rows:
        name = row["INDEX_NAME"]
        info = indexes.get(name)
        if info is None:
            info = indexes[name] = IndexInfo(name=name, columns=[], kind=_index_kind(row))
        info.columns.append(_index_column_expression(row))
    for name, size in _index_sizes(conn, schema, table).items():
        if name in indexes:
            indexes[name].size_bytes = size
    return sorted(indexes.values(), key=lambda i: (i.name != "PRIMARY", i.name))


def _index_sizes(conn, schema: str, table: str) -> Dict[str, int]:
    """Index name -> approximate bytes from InnoDB's persistent statistics
    (pages x page size; refreshed by ANALYZE TABLE / auto-recalc). A cheap
    primary-key lookup, no locks - but it needs SELECT on the `mysql`
    schema, and non-InnoDB tables have no per-index figure, so any failure
    just means no sizes ({}), never a failed Indexes tab. Partitions are
    stored as `table#P#part` (`#p#` on some versions) and summed."""
    try:
        rows = fetch_all(conn, """
            SELECT table_name, index_name, stat_value * @@innodb_page_size AS size_bytes
            FROM mysql.innodb_index_stats
            WHERE database_name = :s AND stat_name = 'size'
              AND (table_name = :t OR table_name LIKE CONCAT(:t, '#%'))
            """, {"s": schema, "t": table})
    except DBAPIError:
        return {}
    partition_prefix = f"{table}#p#".lower()
    sizes: Dict[str, int] = {}
    for row in rows:
        name = row["table_name"]
        # LIKE treats _ and % in the table name as wildcards - re-check exactly.
        if name != table and not name.lower().startswith(partition_prefix):
            continue
        if row["size_bytes"] is not None:
            sizes[row["index_name"]] = sizes.get(row["index_name"], 0) + int(row["size_bytes"])
    return sizes


def get_index_details(conn, schema: str, table: str, index: str) -> IndexDetails:
    rows = [row for row in _statistics(conn, schema, table) if row["INDEX_NAME"] == index]
    if not rows:
        raise LookupError(f"Index {index!r} not found on table {table!r}.")
    first = rows[0]
    columns = [
        IndexColumnDetail(
            position=int(row["SEQ_IN_INDEX"]),
            expression=_index_column_expression(row),
            sort={"A": "ASC", "D": "DESC"}.get(row.get("COLLATION") or "", ""),
            nulls="nullable" if row.get("NULLABLE") == "YES" else "",
        )
        for row in rows
    ]
    properties = [
        ("Name", index),
        ("Schema", schema),
        ("Table", table),
        ("Kind", _index_kind(first)),
        ("Index type", first.get("INDEX_TYPE") or ""),
        ("Unique", "Yes" if str(first.get("NON_UNIQUE")) == "0" else "No"),
    ]
    if "IS_VISIBLE" in first:
        properties.append(("Visible", first["IS_VISIBLE"]))
    if "IGNORED" in first:  # MariaDB 10.6+
        properties.append(("Ignored", first["IGNORED"]))
    properties += [
        ("Cardinality (estimate)", ", ".join(fmt(row.get("CARDINALITY")) for row in rows)),
        ("Column count", str(len(rows))),
        ("Comment", first.get("INDEX_COMMENT") or ""),
    ]
    parts = ", ".join(
        (f"({row['EXPRESSION']})" if row.get("EXPRESSION") else quote(row["COLUMN_NAME"]) + (f"({row['SUB_PART']})" if row.get("SUB_PART") else ""))
        + (" DESC" if row.get("COLLATION") == "D" else "")
        for row in rows
    )
    target = _qualified(schema, table)
    if index == "PRIMARY":
        create_sql = f"ALTER TABLE {target} ADD PRIMARY KEY ({parts});"
    else:
        index_type = first.get("INDEX_TYPE") or ""
        prefix = "UNIQUE " if str(first.get("NON_UNIQUE")) == "0" else ""
        if index_type in ("FULLTEXT", "SPATIAL"):
            prefix = index_type + " "
        using = f" USING {index_type}" if index_type in ("BTREE", "HASH") else ""
        create_sql = f"CREATE {prefix}INDEX {quote(index)} ON {target} ({parts}){using};"
        if first.get("INDEX_COMMENT"):
            create_sql = create_sql[:-1] + f" COMMENT {_literal(first['INDEX_COMMENT'])};"
    return IndexDetails(name=index, table=table, properties=properties, columns=columns, create_sql=create_sql)


def _statistics(conn, schema: str, table: str) -> List[dict]:
    # SELECT * because IS_VISIBLE/EXPRESSION (MySQL 8) and IGNORED
    # (MariaDB) only exist on some servers.
    return fetch_all(conn, """
        SELECT * FROM information_schema.STATISTICS
        WHERE TABLE_SCHEMA = :s AND TABLE_NAME = :t ORDER BY INDEX_NAME, SEQ_IN_INDEX
        """, {"s": schema, "t": table})


def _index_kind(row: dict) -> str:
    if row["INDEX_NAME"] == "PRIMARY":
        return "primary key"
    if row.get("INDEX_TYPE") in ("FULLTEXT", "SPATIAL"):
        return f"{row['INDEX_TYPE'].lower()} index"
    return "unique index" if str(row.get("NON_UNIQUE")) == "0" else "index"


def _index_column_expression(row: dict) -> str:
    if row.get("EXPRESSION"):
        return f"({row['EXPRESSION']})"
    name = row.get("COLUMN_NAME") or ""
    return f"{name}({row['SUB_PART']})" if row.get("SUB_PART") else name


# ----------------------------------------------------------------------
# Object details
# ----------------------------------------------------------------------
def get_object_details(conn, obj: DbObject) -> ObjectDetails:
    if obj.kind == "table":
        return _table_details(conn, obj)
    if obj.kind == "view":
        return _view_details(conn, obj)
    if obj.kind in ("function", "procedure"):
        return _routine_details(conn, obj)
    if obj.kind == "trigger":
        return _trigger_details(conn, obj)
    if obj.kind == "event":
        return _event_details(conn, obj)
    raise ValueError(f"Unsupported object kind: {obj.kind}")


def _show_create(conn, statement: str, column: str) -> str:
    try:
        row = fetch_one(conn, statement)
    except Exception as exc:  # noqa: BLE001 - e.g. missing privilege; show why in the DDL tab
        return f"-- Could not read the definition: {exc}"
    value = row.get(column) if row else None
    if value is None:
        return (
            "-- The server returned no definition. MySQL only shows a routine's body to its\n"
            "-- definer or to accounts with the SHOW_ROUTINE (or global SELECT) privilege."
        )
    return value.rstrip().rstrip(";") + ";"


def _table_details(conn, obj: DbObject) -> ObjectDetails:
    params = {"s": obj.schema, "t": obj.name}
    info = fetch_one(conn, """
        SELECT ENGINE, ROW_FORMAT, TABLE_ROWS, AVG_ROW_LENGTH, DATA_LENGTH, INDEX_LENGTH, DATA_FREE,
               AUTO_INCREMENT, CREATE_TIME, UPDATE_TIME, CHECK_TIME, TABLE_COLLATION, CREATE_OPTIONS, TABLE_COMMENT
        FROM information_schema.TABLES WHERE TABLE_SCHEMA = :s AND TABLE_NAME = :t
        """, params)
    if info is None:
        raise LookupError(f"Table {obj.schema}.{obj.name} not found.")
    total = (info["DATA_LENGTH"] or 0) + (info["INDEX_LENGTH"] or 0)
    properties = [
        ("Name", obj.name),
        ("Database", obj.schema),
        ("Engine", fmt(info["ENGINE"])),
        ("Row format", fmt(info["ROW_FORMAT"])),
        ("Estimated rows", fmt(info["TABLE_ROWS"])),
        ("Average row length", human_bytes(info["AVG_ROW_LENGTH"])),
        ("Total size", human_bytes(total)),
        ("Data size", human_bytes(info["DATA_LENGTH"])),
        ("Indexes size", human_bytes(info["INDEX_LENGTH"])),
        ("Free (allocated, unused)", human_bytes(info["DATA_FREE"])),
        ("Next AUTO_INCREMENT", fmt(info["AUTO_INCREMENT"])),
        ("Collation", fmt(info["TABLE_COLLATION"])),
        ("Created", fmt(info["CREATE_TIME"])),
        ("Last updated", fmt(info["UPDATE_TIME"])),
        ("Last checked", fmt(info["CHECK_TIME"])),
        ("Create options", fmt(info["CREATE_OPTIONS"])),
        ("Comment", fmt(info["TABLE_COMMENT"])),
    ]
    sections = [
        section(conn, "Constraints", """
            SELECT tc.CONSTRAINT_NAME AS `Name`, tc.CONSTRAINT_TYPE AS `Type`,
                   (SELECT GROUP_CONCAT(k.COLUMN_NAME ORDER BY k.ORDINAL_POSITION SEPARATOR ', ')
                      FROM information_schema.KEY_COLUMN_USAGE k
                     WHERE k.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA AND k.TABLE_NAME = tc.TABLE_NAME
                       AND k.CONSTRAINT_NAME = tc.CONSTRAINT_NAME) AS `Columns`,
                   (SELECT cc.CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS cc
                     WHERE cc.CONSTRAINT_SCHEMA = tc.CONSTRAINT_SCHEMA AND cc.CONSTRAINT_NAME = tc.CONSTRAINT_NAME
                     LIMIT 1) AS `Check Clause`
            FROM information_schema.TABLE_CONSTRAINTS tc
            WHERE tc.TABLE_SCHEMA = :s AND tc.TABLE_NAME = :t AND tc.CONSTRAINT_TYPE <> 'FOREIGN KEY'
            ORDER BY tc.CONSTRAINT_TYPE = 'PRIMARY KEY' DESC, tc.CONSTRAINT_NAME
            """, params),
        section(conn, "Foreign Keys", """
            SELECT rc.CONSTRAINT_NAME AS `Name`,
                   GROUP_CONCAT(k.COLUMN_NAME ORDER BY k.ORDINAL_POSITION SEPARATOR ', ') AS `Columns`,
                   CONCAT(k.REFERENCED_TABLE_SCHEMA, '.', k.REFERENCED_TABLE_NAME) AS `References`,
                   GROUP_CONCAT(k.REFERENCED_COLUMN_NAME ORDER BY k.ORDINAL_POSITION SEPARATOR ', ') AS `Referenced Columns`,
                   rc.UPDATE_RULE AS `On Update`, rc.DELETE_RULE AS `On Delete`, rc.MATCH_OPTION AS `Match`
            FROM information_schema.REFERENTIAL_CONSTRAINTS rc
            JOIN information_schema.KEY_COLUMN_USAGE k
              ON k.CONSTRAINT_SCHEMA = rc.CONSTRAINT_SCHEMA AND k.CONSTRAINT_NAME = rc.CONSTRAINT_NAME
             AND k.TABLE_NAME = rc.TABLE_NAME
            WHERE rc.CONSTRAINT_SCHEMA = :s AND rc.TABLE_NAME = :t
            GROUP BY rc.CONSTRAINT_NAME, k.REFERENCED_TABLE_SCHEMA, k.REFERENCED_TABLE_NAME,
                     rc.UPDATE_RULE, rc.DELETE_RULE, rc.MATCH_OPTION
            ORDER BY rc.CONSTRAINT_NAME
            """, params),
        section(conn, "Referenced By", """
            SELECT CONCAT(rc.CONSTRAINT_SCHEMA, '.', rc.TABLE_NAME) AS `Table`, rc.CONSTRAINT_NAME AS `Constraint`,
                   GROUP_CONCAT(k.COLUMN_NAME ORDER BY k.ORDINAL_POSITION SEPARATOR ', ') AS `Columns`,
                   GROUP_CONCAT(k.REFERENCED_COLUMN_NAME ORDER BY k.ORDINAL_POSITION SEPARATOR ', ') AS `Referenced Columns`,
                   rc.UPDATE_RULE AS `On Update`, rc.DELETE_RULE AS `On Delete`
            FROM information_schema.REFERENTIAL_CONSTRAINTS rc
            JOIN information_schema.KEY_COLUMN_USAGE k
              ON k.CONSTRAINT_SCHEMA = rc.CONSTRAINT_SCHEMA AND k.CONSTRAINT_NAME = rc.CONSTRAINT_NAME
             AND k.TABLE_NAME = rc.TABLE_NAME
            WHERE rc.UNIQUE_CONSTRAINT_SCHEMA = :s AND rc.REFERENCED_TABLE_NAME = :t
            GROUP BY rc.CONSTRAINT_SCHEMA, rc.TABLE_NAME, rc.CONSTRAINT_NAME, rc.UPDATE_RULE, rc.DELETE_RULE
            ORDER BY 1, 2
            """, params),
        section(conn, "Triggers", """
            SELECT TRIGGER_NAME AS `Name`, ACTION_TIMING AS `Timing`, EVENT_MANIPULATION AS `Event`,
                   ACTION_ORIENTATION AS `Level`, DEFINER AS `Definer`, CREATED AS `Created`,
                   ACTION_STATEMENT AS `Statement`
            FROM information_schema.TRIGGERS
            WHERE EVENT_OBJECT_SCHEMA = :s AND EVENT_OBJECT_TABLE = :t ORDER BY ACTION_TIMING, EVENT_MANIPULATION, ACTION_ORDER
            """, params),
        section(conn, "Partitions", """
            SELECT PARTITION_NAME AS `Partition`, SUBPARTITION_NAME AS `Subpartition`,
                   PARTITION_METHOD AS `Method`, PARTITION_EXPRESSION AS `Expression`,
                   PARTITION_DESCRIPTION AS `Values`, TABLE_ROWS AS `Est. Rows`,
                   DATA_LENGTH AS `Data Bytes`, INDEX_LENGTH AS `Index Bytes`, PARTITION_COMMENT AS `Comment`
            FROM information_schema.PARTITIONS
            WHERE TABLE_SCHEMA = :s AND TABLE_NAME = :t AND PARTITION_NAME IS NOT NULL
            ORDER BY PARTITION_ORDINAL_POSITION, SUBPARTITION_ORDINAL_POSITION
            """, params),
        _grants_section(conn, obj),
    ]
    ddl = _show_create(conn, f"SHOW CREATE TABLE {_qualified(obj.schema, obj.name)}", "Create Table")
    triggers = [row[0] for row in sections[3].rows]
    for trigger in triggers:
        ddl += "\n\n" + _show_create(conn, f"SHOW CREATE TRIGGER {_qualified(obj.schema, trigger)}", "SQL Original Statement")
    return ObjectDetails(properties=properties, sections=sections, ddl=ddl)


def _grants_section(conn, obj: DbObject):
    return section(conn, "Grants", """
        SELECT GRANTEE AS `Grantee`, PRIVILEGE_TYPE AS `Privilege`, IS_GRANTABLE AS `Grantable`, 'table' AS `Level`
        FROM information_schema.TABLE_PRIVILEGES WHERE TABLE_SCHEMA = :s AND TABLE_NAME = :t
        UNION ALL
        SELECT GRANTEE, CONCAT(PRIVILEGE_TYPE, ' (', COLUMN_NAME, ')'), IS_GRANTABLE, 'column'
        FROM information_schema.COLUMN_PRIVILEGES WHERE TABLE_SCHEMA = :s AND TABLE_NAME = :t
        UNION ALL
        SELECT GRANTEE, PRIVILEGE_TYPE, IS_GRANTABLE, 'database'
        FROM information_schema.SCHEMA_PRIVILEGES WHERE TABLE_SCHEMA = :s
        ORDER BY 1, 4, 2
        """, {"s": obj.schema, "t": obj.name})


def _view_details(conn, obj: DbObject) -> ObjectDetails:
    params = {"s": obj.schema, "t": obj.name}
    info = fetch_one(conn, """
        SELECT CHECK_OPTION, IS_UPDATABLE, DEFINER, SECURITY_TYPE, CHARACTER_SET_CLIENT, COLLATION_CONNECTION
        FROM information_schema.VIEWS WHERE TABLE_SCHEMA = :s AND TABLE_NAME = :t
        """, params)
    if info is None:
        raise LookupError(f"View {obj.schema}.{obj.name} not found.")
    properties = [
        ("Name", obj.name),
        ("Database", obj.schema),
        ("Updatable", fmt(info["IS_UPDATABLE"])),
        ("Check option", fmt(info["CHECK_OPTION"])),
        ("Definer", fmt(info["DEFINER"])),
        ("SQL security", fmt(info["SECURITY_TYPE"])),
        ("Character set (client)", fmt(info["CHARACTER_SET_CLIENT"])),
        ("Collation (connection)", fmt(info["COLLATION_CONNECTION"])),
    ]
    sections = [
        section(conn, "Dependencies", """
            SELECT CONCAT(TABLE_SCHEMA, '.', TABLE_NAME) AS `Object`
            FROM information_schema.VIEW_TABLE_USAGE WHERE VIEW_SCHEMA = :s AND VIEW_NAME = :t ORDER BY 1
            """, params),
        _grants_section(conn, obj),
    ]
    ddl = _show_create(conn, f"SHOW CREATE VIEW {_qualified(obj.schema, obj.name)}", "Create View")
    return ObjectDetails(properties=properties, sections=sections, ddl=ddl)


def _routine_details(conn, obj: DbObject) -> ObjectDetails:
    routine_type = "PROCEDURE" if obj.kind == "procedure" else "FUNCTION"
    params = {"s": obj.schema, "n": obj.name, "type": routine_type}
    info = fetch_one(conn, """
        SELECT DTD_IDENTIFIER, ROUTINE_BODY, EXTERNAL_LANGUAGE, IS_DETERMINISTIC, SQL_DATA_ACCESS, SECURITY_TYPE,
               DEFINER, CREATED, LAST_ALTERED, SQL_MODE, ROUTINE_COMMENT, CHARACTER_SET_CLIENT
        FROM information_schema.ROUTINES
        WHERE ROUTINE_SCHEMA = :s AND ROUTINE_NAME = :n AND ROUTINE_TYPE = :type
        """, params)
    if info is None:
        raise LookupError(f"{routine_type.title()} {obj.schema}.{obj.name} not found.")
    properties = [("Name", obj.name), ("Database", obj.schema), ("Kind", routine_type.lower())]
    if routine_type == "FUNCTION":
        properties.append(("Returns", fmt(info["DTD_IDENTIFIER"])))
    properties += [
        ("Body", fmt(info["ROUTINE_BODY"])),
        ("Language", fmt(info.get("EXTERNAL_LANGUAGE") or "SQL")),
        ("Deterministic", fmt(info["IS_DETERMINISTIC"])),
        ("SQL data access", fmt(info["SQL_DATA_ACCESS"])),
        ("SQL security", fmt(info["SECURITY_TYPE"])),
        ("Definer", fmt(info["DEFINER"])),
        ("Created", fmt(info["CREATED"])),
        ("Last altered", fmt(info["LAST_ALTERED"])),
        ("SQL mode", fmt(info["SQL_MODE"])),
        ("Comment", fmt(info["ROUTINE_COMMENT"])),
    ]
    sections = [
        section(conn, "Parameters", """
            SELECT ORDINAL_POSITION AS `#`, COALESCE(PARAMETER_MODE, 'RETURNS') AS `Mode`,
                   PARAMETER_NAME AS `Name`, DTD_IDENTIFIER AS `Type`
            FROM information_schema.PARAMETERS
            WHERE SPECIFIC_SCHEMA = :s AND SPECIFIC_NAME = :n AND ROUTINE_TYPE = :type
            ORDER BY ORDINAL_POSITION
            """, params),
    ]
    column = "Create Procedure" if routine_type == "PROCEDURE" else "Create Function"
    ddl = _show_create(conn, f"SHOW CREATE {routine_type} {_qualified(obj.schema, obj.name)}", column)
    return ObjectDetails(properties=properties, sections=sections, ddl=ddl)


def _trigger_details(conn, obj: DbObject) -> ObjectDetails:
    info = fetch_one(conn, """
        SELECT EVENT_OBJECT_TABLE, ACTION_TIMING, EVENT_MANIPULATION, ACTION_ORIENTATION, ACTION_ORDER,
               DEFINER, CREATED, SQL_MODE
        FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA = :s AND TRIGGER_NAME = :n
        """, {"s": obj.schema, "n": obj.name})
    if info is None:
        raise LookupError(f"Trigger {obj.schema}.{obj.name} not found.")
    properties = [
        ("Name", obj.name),
        ("Table", f"{obj.schema}.{info['EVENT_OBJECT_TABLE']}"),
        ("Timing", fmt(info["ACTION_TIMING"])),
        ("Event", fmt(info["EVENT_MANIPULATION"])),
        ("Level", f"FOR EACH {fmt(info['ACTION_ORIENTATION'])}"),
        ("Order", fmt(info["ACTION_ORDER"])),
        ("Definer", fmt(info["DEFINER"])),
        ("Created", fmt(info["CREATED"])),
        ("SQL mode", fmt(info["SQL_MODE"])),
    ]
    ddl = _show_create(conn, f"SHOW CREATE TRIGGER {_qualified(obj.schema, obj.name)}", "SQL Original Statement")
    return ObjectDetails(properties=properties, sections=[], ddl=ddl)


def _event_details(conn, obj: DbObject) -> ObjectDetails:
    info = fetch_one(conn, """
        SELECT DEFINER, TIME_ZONE, EVENT_TYPE, EXECUTE_AT, INTERVAL_VALUE, INTERVAL_FIELD, STARTS, ENDS, STATUS,
               ON_COMPLETION, CREATED, LAST_ALTERED, LAST_EXECUTED, EVENT_COMMENT
        FROM information_schema.EVENTS WHERE EVENT_SCHEMA = :s AND EVENT_NAME = :n
        """, {"s": obj.schema, "n": obj.name})
    if info is None:
        raise LookupError(f"Event {obj.schema}.{obj.name} not found.")
    schedule = (
        f"AT {fmt(info['EXECUTE_AT'])}"
        if info["EVENT_TYPE"] == "ONE TIME"
        else f"EVERY {fmt(info['INTERVAL_VALUE'])} {fmt(info['INTERVAL_FIELD'])}"
    )
    properties = [
        ("Name", obj.name),
        ("Database", obj.schema),
        ("Status", fmt(info["STATUS"])),
        ("Type", fmt(info["EVENT_TYPE"])),
        ("Schedule", schedule),
        ("Starts", fmt(info["STARTS"])),
        ("Ends", fmt(info["ENDS"])),
        ("On completion", fmt(info["ON_COMPLETION"])),
        ("Last executed", fmt(info["LAST_EXECUTED"])),
        ("Time zone", fmt(info["TIME_ZONE"])),
        ("Definer", fmt(info["DEFINER"])),
        ("Created", fmt(info["CREATED"])),
        ("Last altered", fmt(info["LAST_ALTERED"])),
        ("Comment", fmt(info["EVENT_COMMENT"])),
    ]
    ddl = _show_create(conn, f"SHOW CREATE EVENT {_qualified(obj.schema, obj.name)}", "Create Event")
    return ObjectDetails(properties=properties, sections=[], ddl=ddl)


# ----------------------------------------------------------------------
# Server views
# ----------------------------------------------------------------------
def get_server_view(conn, key: str) -> QueryResult:
    if key == "overview":
        row = fetch_required(conn, """
            SELECT VERSION() AS version, @@version_comment AS comment, DATABASE() AS db, CURRENT_USER() AS current_user_,
                   USER() AS login, @@hostname AS hostname, @@port AS port, @@character_set_server AS charset,
                   @@collation_server AS collation, @@time_zone AS tz, @@system_time_zone AS system_tz,
                   @@max_connections AS max_connections, @@default_storage_engine AS engine, @@sql_mode AS sql_mode,
                   @@read_only AS read_only
            """)
        status = {r[0].lower(): r[1] for r in fetch_result(conn, "SHOW GLOBAL STATUS WHERE Variable_name IN ('Uptime', 'Threads_connected', 'Questions')").rows}
        size = fetch_required(conn, "SELECT SUM(DATA_LENGTH + INDEX_LENGTH) AS size, COUNT(*) AS tables_ FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()")
        uptime = int(status.get("uptime") or 0)
        days, rem = divmod(uptime, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, seconds = divmod(rem, 60)
        return pivot([
            ("Version", f"{row['version']} ({row['comment']})"),
            ("Database", row["db"]),
            ("Database size", human_bytes(size["size"]) if size else ""),
            ("Tables and views", size["tables_"] if size else ""),
            ("Connected as (current user / login)", f"{row['current_user_']} / {row['login']}"),
            ("Server host / port", f"{row['hostname']}:{row['port']}"),
            ("Uptime", f"{days}d {hours:02}:{minutes:02}:{seconds:02}" if uptime else ""),
            ("Connected threads / max_connections", f"{status.get('threads_connected', '')} / {row['max_connections']}"),
            ("Statements executed (Questions)", status.get("questions", "")),
            ("Character set / collation", f"{row['charset']} / {row['collation']}"),
            ("Time zone (session / system)", f"{row['tz']} / {row['system_tz']}"),
            ("Default storage engine", row["engine"]),
            ("SQL mode", row["sql_mode"]),
            ("Read only", bool(row["read_only"])),
        ])
    if key == "variables":
        return _renamed(fetch_result(conn, "SHOW GLOBAL VARIABLES"), ["Variable", "Value"])
    if key == "status":
        return _renamed(fetch_result(conn, "SHOW GLOBAL STATUS"), ["Counter", "Value"])
    if key == "users":
        return fetch_first_working(conn, [
            """
            SELECT User AS `User`, Host AS `Host`, account_locked AS `Locked`, password_expired AS `Password Expired`,
                   password_last_changed AS `Password Changed`, plugin AS `Auth Plugin`,
                   max_user_connections AS `Max Connections`, Super_priv AS `Super`, Grant_priv AS `Grant`
            FROM mysql.user ORDER BY User, Host
            """,
            """
            SELECT User AS `User`, Host AS `Host`, is_role AS `Is Role`, password_expired AS `Password Expired`,
                   plugin AS `Auth Plugin`, max_user_connections AS `Max Connections`, Super_priv AS `Super`,
                   Grant_priv AS `Grant`
            FROM mysql.user ORDER BY User, Host
            """,
            "SELECT User AS `User`, Host AS `Host` FROM mysql.user ORDER BY User, Host",
        ])
    if key == "role_edges":
        return fetch_first_working(conn, [
            """
            SELECT FROM_USER AS `Role`, FROM_HOST AS `Role Host`, TO_USER AS `Granted To`, TO_HOST AS `Grantee Host`,
                   WITH_ADMIN_OPTION AS `Admin Option`
            FROM mysql.role_edges ORDER BY 1, 3
            """,
            """
            SELECT Role AS `Role`, User AS `Granted To`, Host AS `Grantee Host`, Admin_option AS `Admin Option`
            FROM mysql.roles_mapping ORDER BY 1, 2
            """,
        ])
    if key == "privileges":
        return fetch_result(conn, """
            SELECT GRANTEE AS `Grantee`, 'global' AS `Level`, '' AS `Database`, PRIVILEGE_TYPE AS `Privilege`,
                   IS_GRANTABLE AS `Grantable`
            FROM information_schema.USER_PRIVILEGES
            UNION ALL
            SELECT GRANTEE, 'database', TABLE_SCHEMA, PRIVILEGE_TYPE, IS_GRANTABLE
            FROM information_schema.SCHEMA_PRIVILEGES
            ORDER BY 1, 2, 3, 4
            """)
    if key == "my_grants":
        return _renamed(fetch_result(conn, "SHOW GRANTS"), ["Grant"])
    if key == "plugins":
        return fetch_result(conn, """
            SELECT PLUGIN_NAME AS `Plugin`, PLUGIN_VERSION AS `Version`, PLUGIN_STATUS AS `Status`,
                   PLUGIN_TYPE AS `Type`, PLUGIN_LIBRARY AS `Library`, LOAD_OPTION AS `Load Option`,
                   PLUGIN_DESCRIPTION AS `Description`
            FROM information_schema.PLUGINS ORDER BY PLUGIN_TYPE, PLUGIN_NAME
            """)
    if key == "engines":
        return fetch_result(conn, """
            SELECT ENGINE AS `Engine`, SUPPORT AS `Support`, TRANSACTIONS AS `Transactions`, XA AS `XA`,
                   SAVEPOINTS AS `Savepoints`, COMMENT AS `Comment`
            FROM information_schema.ENGINES ORDER BY SUPPORT = 'DEFAULT' DESC, ENGINE
            """)
    if key == "charsets":
        return fetch_result(conn, """
            SELECT CHARACTER_SET_NAME AS `Character Set`, DEFAULT_COLLATE_NAME AS `Default Collation`,
                   MAXLEN AS `Max Bytes`, DESCRIPTION AS `Description`
            FROM information_schema.CHARACTER_SETS ORDER BY 1
            """)
    if key == "sessions":
        return fetch_result(conn, """
            SELECT ID AS `ID`, USER AS `User`, HOST AS `Host`, DB AS `Database`, COMMAND AS `Command`,
                   TIME AS `Seconds`, STATE AS `State`, INFO AS `Query`,
                   CASE WHEN ID = CONNECTION_ID() THEN 'this viewer' ELSE '' END AS `Note`
            FROM information_schema.PROCESSLIST ORDER BY COMMAND = 'Sleep', TIME DESC
            """)
    if key == "transactions":
        return fetch_result(conn, """
            SELECT trx_id AS `Transaction`, trx_state AS `State`, trx_started AS `Started`,
                   trx_mysql_thread_id AS `Thread`, trx_isolation_level AS `Isolation`,
                   trx_rows_locked AS `Rows Locked`, trx_rows_modified AS `Rows Modified`,
                   trx_tables_locked AS `Tables Locked`, trx_wait_started AS `Waiting Since`, trx_query AS `Query`
            FROM information_schema.INNODB_TRX ORDER BY trx_started
            """)
    if key == "locks":
        return fetch_first_working(conn, [
            """
            SELECT l.ENGINE_TRANSACTION_ID AS `Transaction`, t.PROCESSLIST_ID AS `Thread`,
                   l.OBJECT_SCHEMA AS `Database`, l.OBJECT_NAME AS `Table`, l.INDEX_NAME AS `Index`,
                   l.LOCK_TYPE AS `Lock Type`, l.LOCK_MODE AS `Mode`, l.LOCK_STATUS AS `Status`, l.LOCK_DATA AS `Data`
            FROM performance_schema.data_locks l
            LEFT JOIN performance_schema.threads t ON t.THREAD_ID = l.THREAD_ID
            ORDER BY l.LOCK_STATUS = 'GRANTED', l.ENGINE_TRANSACTION_ID
            """,
            """
            SELECT lock_trx_id AS `Transaction`, lock_table AS `Table`, lock_index AS `Index`, lock_type AS `Lock Type`,
                   lock_mode AS `Mode`, lock_data AS `Data`
            FROM information_schema.INNODB_LOCKS
            """,
        ])
    if key == "table_stats":
        return fetch_result(conn, """
            SELECT TABLE_NAME AS `Table`, TABLE_TYPE AS `Type`, ENGINE AS `Engine`, TABLE_ROWS AS `Est. Rows`,
                   DATA_LENGTH + INDEX_LENGTH AS `Total Bytes`, DATA_LENGTH AS `Data Bytes`,
                   INDEX_LENGTH AS `Index Bytes`, DATA_FREE AS `Free Bytes`, AUTO_INCREMENT AS `Next Auto Increment`,
                   UPDATE_TIME AS `Last Update`
            FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() ORDER BY 5 DESC
            """)
    if key == "replication":
        result = fetch_first_working(conn, ["SHOW REPLICA STATUS", "SHOW SLAVE STATUS"])
        if not result.rows:
            return pivot([("Replication", "This server is not configured as a replica.")])
        return pivot(zip(result.columns, result.rows[0]))
    raise ValueError(f"Unknown server view: {key}")


def _renamed(result: QueryResult, columns: List[str]) -> QueryResult:
    return QueryResult(columns=columns[: len(result.columns)] + result.columns[len(columns):], rows=result.rows)


def _literal(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "''") + "'"
