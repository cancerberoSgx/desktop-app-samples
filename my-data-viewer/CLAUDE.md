# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A wxPython desktop app for exploring databases and CSV files: users pick a **profile**,
and everything else (currently just data sources) belongs to that profile. A data
source can be browsed (schemas, tables, views, routines, sequences, types,
triggers, ... and server-level settings/roles/sessions/locks/statistics - all
read-only) and queried via arbitrary SQL. `csv`/`json` are implemented via DuckDB,
and `sqlite`/`postgres`/`mysql` via SQLAlchemy (see `app/drivers.py`).

## Commands

```bash
# Setup
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run
python3 main.py

# Build a standalone executable (Linux/Windows/macOS - must build on the target OS)
.venv/bin/pip install pyinstaller     # once, into THIS project's venv
.venv/bin/pyinstaller --noconfirm mydataviewer.spec
./dist/mydataviewer/mydataviewer      # the runnable output - see packaging gotchas below
```

There is no linter or test suite configured in this repo yet.

## Architecture

### Startup wiring (`app/frame.py`)

`MainFrame.__init__` does all composition-root work: opens the single sqlite3
connection (`app/db/connection.py`), runs pending migrations against it
(`app/db/migrator.py`), builds the repositories on top of that one connection, then
resolves which profile is active before building any page. There is no dependency
injection framework - everything is wired by hand in this one place.

### Profiles scope everything

- `MainFrame._bootstrap_active_profile()` runs on every startup: if zero profiles
  exist it silently creates one named `"default"` (no prompt to the user - this was
  an explicit product decision, don't add one back without checking). It then
  restores whichever profile id was last saved in the `settings` key/value table,
  falling back to the first profile if that stored id no longer exists.
- The active profile id lives in-memory as `MainFrame.active_profile_id` and is
  threaded into `DatasourcesPage` at construction time. `ProfilesPage` never touches
  datasources directly - activating a profile calls `MainFrame._on_activate_profile`,
  which updates `settings` and calls `DatasourcesPage.set_profile(...)` to reload.
- `MainFrame._on_profiles_changed()` is called after any create/edit/delete on the
  Profiles screen and re-validates that the active profile still exists (deleting a
  profile cascades to its datasources via the `profile_id` FK's `ON DELETE CASCADE`;
  deleting the last remaining profile re-triggers the same auto-create-"default" path
  as a cold start).
- Any new concept that's meant to belong to a profile needs its own `profile_id`
  column and must be scoped through the same pattern (repository method takes
  `profile_id`, page is constructed with the current profile and exposes
  `set_profile()`).

### Repository pattern

One `<Concept>Repository` class per concept (`ProfileRepository`,
`DatasourceRepository`, `SettingsRepository`, all in `app/repositories.py`), each
doing plain SQL against the shared `sqlite3.Connection` (row_factory is
`sqlite3.Row`). This is the established convention - new concepts should follow it
rather than introducing an ORM or a different data-access style.

`DatasourceRepository` has two distinct halves:
1. CRUD against the local `datasources` sqlite table (scoped by `profile_id`).
2. "Live" operations against the actual external source - `list_tables`,
   `list_columns`, `list_indexes`, `execute_sql` - which delegate through
   `drivers.get_driver(datasource)` to a per-type driver class (`app/drivers.py`:
   `CsvDriver`/`JsonDriver` on a shared DuckDB base, and `SqliteDriver`/
   `PostgresDriver`/`MysqlDriver` on `SqlAlchemyDriver`). The csv/json drivers
   register the file as a DuckDB view via the **relation API**
   (`con.read_csv(path).create_view(name)`), deliberately not by
   string-interpolating the file path into SQL (DuckDB also can't bind a `?`
   parameter inside `CREATE VIEW ... read_csv_auto(?)` - it raises `BinderException`,
   which is why the relation API is used instead). Adding another database means
   a driver class here, wired into `get_driver()` and `driver_class()`, plus a
   catalog module (see below). Table operations take an optional `schema`; build
   SQL identifiers with `DatasourceRepository.qualified_name()` (backticks on
   MySQL, double quotes elsewhere), never by hand-quoting with `"..."`.

### Database objects and server views (`app/catalog/`, Objects / Server tabs)

Data Explore's **Objects** tab (tree of schemas -> per-kind folders -> objects)
and **Server** tab are driven entirely by each driver, through two layers:

- **Static capabilities** (class attributes, readable on the UI thread with no
  connection via `drivers.driver_class(type)` / the repository's
  `object_kinds`, `detail_tabs`, `server_views`, `qualified_name`):
  `OBJECT_KINDS` (tree folders, keys of `models.KIND_LABELS`), `DETAIL_TABS`
  (kind -> extra tab titles shown between "Properties" and "DDL" - known up
  front so tabs exist before any query) and `SERVER_VIEWS` (`ServerView`
  entries; `live=True` ones offer auto-refresh).
- **Live calls** (run through TaskManager): `list_schemas(include_system)`
  -> `(schemas, default)`, `list_objects(schema)` -> `{kind: [DbObject]}`,
  `get_object_details(DbObject)` -> `ObjectDetails` (properties + `DetailSection`s
  + ddl), `get_server_view(key)` -> `QueryResult`.

The SQL lives in one module per dialect under `app/catalog/` (`postgres.py`,
`mysql.py`, `sqlite.py`, `duckdb_files.py`), returning the dialect-neutral
models from `app/models.py`. The UI (`object_details_view.py`,
`server_tab.py`, `ObjectsTab`/`TableDetailPanel` in `data_explore_page.py`)
renders those generically - **supporting a new dialect or object kind means
a catalog module + driver class attributes, not new UI.**

Conventions:
- Everything is **read-only** (product decision) - no kill session, refresh
  matview, DROP, etc. without checking first.
- Catalog connections are opened in AUTOCOMMIT (`_catalog_connection`) so on
  postgres one failing section query doesn't abort the rest; build sections
  with `catalog.common.section()`, which turns a failure into that section's
  `error` instead of failing the whole object.
- Missing privileges must surface as `catalog.common.PermissionDeniedError`
  (`translate_error`/`is_permission_error` map psycopg2 `42501` and MySQL
  errnos) - the UI shows them inline as "Permission denied", never as a popup.
- Use `fetch_first_working()` where catalogs differ across versions/flavours
  (MySQL vs MariaDB, old vs new Postgres).
- MySQL: a datasource is one database, shown as the single schema.
  Extension-owned and implicitly-created postgres objects are left out of the
  tree. System schemas are hidden unless Preferences > "Show system schemas"
  (`settings` key `show_system_schemas`) is on.
- Loads the user triggers by navigating use `TaskManager.run_when_idle(key,
  ...)` (queued until the single task slot is free, latest request per key
  wins) instead of `start()`, which silently refuses while busy.

### Migrations (`app/db/migrations/*.sql`)

Schema changes are made by **adding a new numbered `.sql` file** (next sequence
number, e.g. `0005_...sql`) - never edit an already-applied migration.
`run_migrations()` applies any file not yet recorded in `schema_migrations`, in
filename order, once per file. `app/db/paths.py` resolves the migrations directory
via `sys._MEIPASS` when frozen so it works both from source and from a PyInstaller
build - **any new migration file must also be picked up by the existing
`datas=[('app/db/migrations', 'app/db/migrations')]` glob-style entry in
`mydataviewer.spec`** (it already covers the whole directory, so no spec change is
needed unless the directory itself moves).

### Version (`app/version.py`, `VERSION`)

`app/version.py::get_version()` reads the plain-text `VERSION` file at the
project root (via `app/db/paths.py::project_root()` - the same
frozen-vs-source resolution the migrations dir uses) and is what both the
Help > About menu item and the sidebar's About page display. It is **not**
derived from git (`git describe` etc.) - a PyInstaller build has no `.git`
directory to read that from at runtime, so `VERSION` is baked in at build
time instead. Anywhere this file needs to be read from, it must also be
**bundled alongside `main.py`/`app/`**:
- `mydataviewer.spec`'s `datas=[...]` includes `('VERSION', '.')`.
- `aur/PKGBUILD`'s `package()` copies `VERSION` next to `main.py` under
  `/usr/lib/mydataviewer/`, same as it does for `main.py` itself.

See the root `README.md`'s "Versioning" section and `AUR.md` for how
`VERSION` gets bumped (`scripts/bump-app-version.py`) and how it flows into
release tags, GitHub Actions artifact filenames, and the AUR package's
`pkgver`.

### App icon (`app/app_icon.py`, `app/assets/icons/`)

`mydataviewer.svg` is the source; the PNG sizes, `.ico` and `.icns` next to
it are generated by `.venv/bin/python scripts/generate_icons.py` (needs
`rsvg-convert` + Pillow - dev only) and committed. `MainFrame` sets them as
the window icon via `app_icon_bundle()`. These places must agree on the id
`mydataviewer`:
- `main.py` sets `sys.argv[0] = APP_ID` before `wx.App()` - GTK derives the
  X11 WM_CLASS / Wayland app_id from argv[0], which would otherwise be
  `main.py` (shared by every app in this monorepo).
- `aur/mydataviewer.desktop`'s `Icon=` and `StartupWMClass=`.
- `aur/PKGBUILD` installs the icons into `/usr/share/icons/hicolor/` under
  that name.
- `mydataviewer.spec` bundles `app/assets/icons` and uses the `.ico`
  (Windows executable) and `.icns` (macOS `BUNDLE`).

### UI structure

Left `Sidebar` (icon buttons, `app/sidebar.py`) drives a `wx.Simplebook` in
`MainFrame` - `SIDEBAR_ITEMS` order must match the order pages are added to the book
(`Sidebar._on_button_clicked` selects by index). Each screen is a
`<concept>_page.py` (list/filter/CRUD toolbar built on `wx.ListCtrl`) +
`<concept>_dialog.py` (modal `wx.Dialog` create/edit form) pair - see
`profiles_page.py`/`profiles_dialog.py` and `datasources_page.py`/
`datasources_dialog.py` for the pattern to follow when adding a new concept's screen.

### Result grid and large values (`app/query_result_view.py`, `app/cell_format.py`)

The results grid (`_QueryResultTable`) must **never return a raw/full value from
`GetValue()`** - wx calls it for every visible cell on every repaint and measures the
whole string, so a single 1 MB text/json cell froze scrolling/resizing for seconds
(see `test_large_values` in the "backend local" postgres datasource for a repro
table). It returns `cell_format.preview_text()` instead: bounded (Preferences >
"Cell preview length", stored in `settings` as `cell_preview_length`, default 300),
single-line, cached per page. Full values are only materialised on demand -
`cell_format.full_text()` for copy (with a confirmation above 10 MB) and
`ValueViewerDialog` (double-click / Enter / "View Value…") for viewing, which
pretty-prints off the UI thread and splits >10k-char lines for display because
Scintilla is equally slow with one multi-MB line.

### PyInstaller packaging gotchas (already bit us once - see git history)

- **Always build with this project's own venv's pyinstaller**
  (`.venv/bin/pyinstaller`), never a bare `pyinstaller` resolved from `PATH` - it can
  silently resolve to a *different* project's venv that lacks `duckdb`, producing a
  build that fails at runtime with `ModuleNotFoundError: No module named 'duckdb'`.
- **Build via `pyinstaller --noconfirm mydataviewer.spec`**, not
  `pyinstaller ... main.py` - the latter regenerates/overwrites `mydataviewer.spec`
  from scratch, silently wiping the `datas` entry that bundles the SQL migrations.
- **SQLAlchemy imports DBAPI drivers by name at runtime** (invisible to
  PyInstaller's analysis) - `pymysql`/`psycopg2` are listed in the spec's
  `hiddenimports`; add any new DBAPI driver there too.
- **The runnable output is `dist/mydataviewer/mydataviewer`.** `build/` is
  PyInstaller's intermediate scratch directory and is never a complete, runnable
  tree - executing anything under it will fail to find shared libraries.
