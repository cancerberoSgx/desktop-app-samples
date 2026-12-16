from typing import Callable, Dict, List, Optional, Tuple

import wx

from .cell_format import format_size
from .drivers import CancelToken
from .index_details_dialog import IndexDetailsDialog
from .models import KIND_LABELS, KIND_SINGULAR, RELATION_KINDS, ColumnInfo, Datasource, DbObject, IndexInfo, QueryResult, Script
from .object_details_view import DetailPages, DetailsCache, MessagePanel, ObjectInfoPanel, describe_load_error, load_details
from .query_result_view import QueryResultPanel, StaticQuerySource, TableQuerySource
from .repositories import DatasourceRepository, ScriptRepository
from .server_tab import ServerTab
from .sql_editor import SqlEditor
from .task_manager import TaskManager


class TableMetadataCache:
    """In-memory cache of what the Objects tab has fetched for a datasource:
    its schema list, each loaded schema's objects, each table's columns/
    indexes and each table's *default* Data-tab view (page 0, no filter, no
    sort - exactly what selecting a table first shows). Every one of those
    is a real driver round-trip, so re-selecting something already looked
    at this session is served from here; the "Reload" button next to the
    datasource name is the explicit way to force a re-fetch when the user
    knows the underlying schema or data changed.

    Interactive changes within a table - sort, filter, pagination - always
    query live and never touch this cache: only the exact default view
    `DataTab.load()` produces is cached/served (see its `on_first_result`
    callback into `QueryResultPanel.load()`), since those are the same query
    being asked again; anything else is a genuinely different query the user
    is actively requesting.

    Keyed by datasource id, plus schema or `DbObject` (frozen, hashable),
    so different datasources - or the same datasource reconnected to after
    edits - don't bleed into each other except via an explicit
    invalidate(). Owned by DataExplorePage for the page's lifetime, so it
    also survives switching away to another datasource and back within the
    same session. Object details (constraints, DDL, ...) live in the
    separate `DetailsCache`."""

    def __init__(self) -> None:
        self._schemas: Dict[Optional[int], Tuple[List[str], str]] = {}
        self._objects: Dict[Tuple[Optional[int], str], Dict[str, List[DbObject]]] = {}
        self._columns: Dict[Tuple[Optional[int], DbObject], List[ColumnInfo]] = {}
        self._indexes: Dict[Tuple[Optional[int], DbObject], List[IndexInfo]] = {}
        self._data: Dict[Tuple[Optional[int], DbObject], Tuple[int, QueryResult]] = {}

    def get_schemas(self, datasource: Datasource) -> Optional[Tuple[List[str], str]]:
        return self._schemas.get(datasource.id)

    def set_schemas(self, datasource: Datasource, schemas: List[str], default: str) -> None:
        self._schemas[datasource.id] = (schemas, default)

    def get_objects(self, datasource: Datasource, schema: str) -> Optional[Dict[str, List[DbObject]]]:
        return self._objects.get((datasource.id, schema))

    def set_objects(self, datasource: Datasource, schema: str, objects: Dict[str, List[DbObject]]) -> None:
        self._objects[(datasource.id, schema)] = objects

    def get_columns(self, datasource: Datasource, table: DbObject) -> Optional[List[ColumnInfo]]:
        return self._columns.get((datasource.id, table))

    def set_columns(self, datasource: Datasource, table: DbObject, columns: List[ColumnInfo]) -> None:
        self._columns[(datasource.id, table)] = columns

    def get_indexes(self, datasource: Datasource, table: DbObject) -> Optional[List[IndexInfo]]:
        return self._indexes.get((datasource.id, table))

    def set_indexes(self, datasource: Datasource, table: DbObject, indexes: List[IndexInfo]) -> None:
        self._indexes[(datasource.id, table)] = indexes

    def get_data(self, datasource: Datasource, table: DbObject) -> Optional[Tuple[int, QueryResult]]:
        """Returns (total_records, QueryResult) for `table`'s default view,
        or None if it hasn't been loaded (or was invalidated) this session."""
        return self._data.get((datasource.id, table))

    def set_data(self, datasource: Datasource, table: DbObject, total_records: int, result: QueryResult) -> None:
        self._data[(datasource.id, table)] = (total_records, result)

    def invalidate(self, datasource: Datasource) -> None:
        """Drop every cached entry for `datasource` so the next load
        re-fetches everything from scratch."""
        self._schemas.pop(datasource.id, None)
        for store in (self._objects, self._columns, self._indexes, self._data):
            for key in [k for k in store if k[0] == datasource.id]:
                del store[key]


def _split_sql_statements(script: str) -> List[str]:
    """Split a script into individual statements on top-level ';' characters
    - quote-aware (a ';' inside a '...' or "..." string doesn't end the
    statement early) but not a full SQL parser, which is enough for the
    "run whole script" case since each statement is then executed on its
    own via execute_sql."""
    statements = []
    current: List[str] = []
    quote_char = None
    for ch in script:
        if quote_char:
            current.append(ch)
            if ch == quote_char:
                quote_char = None
            continue
        if ch in ("'", '"'):
            quote_char = ch
            current.append(ch)
            continue
        if ch == ";":
            statement = "".join(current).strip()
            if statement:
                statements.append(statement)
            current = []
            continue
        current.append(ch)
    tail = "".join(current).strip()
    if tail:
        statements.append(tail)
    return statements


def _copy_to_clipboard(text: str) -> None:
    if wx.TheClipboard.Open():
        wx.TheClipboard.SetData(wx.TextDataObject(text))
        wx.TheClipboard.Close()


def _popup_copy_menu(window: wx.Window, label: str, text: str) -> None:
    """Show a one-item context menu on `window` that copies `text`."""
    menu = wx.Menu()
    item = menu.Append(wx.ID_ANY, label)
    menu.Bind(wx.EVT_MENU, lambda evt: _copy_to_clipboard(text), item)
    window.PopupMenu(menu)
    menu.Destroy()


def _bind_copy_name_menu(list_ctrl: wx.ListCtrl, label: str) -> None:
    """Right-click on a row of a report ListCtrl -> copy its first column."""

    def on_right_click(event: wx.ListEvent) -> None:
        index = event.GetIndex()
        if index == wx.NOT_FOUND:
            return
        _popup_copy_menu(list_ctrl, label, list_ctrl.GetItemText(index, 0))

    list_ctrl.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, on_right_click)


class FieldsTab(wx.Panel):
    """Table fields: name, type, constraints, default and comment."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent)
        sizer = wx.BoxSizer(wx.VERTICAL)
        self._list = wx.ListCtrl(self, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        self._list.InsertColumn(0, "Field", width=200)
        self._list.InsertColumn(1, "Type", width=140)
        self._list.InsertColumn(2, "Constraints", width=240)
        self._list.InsertColumn(3, "Default", width=180)
        self._list.InsertColumn(4, "Comment", width=220)
        _bind_copy_name_menu(self._list, "Copy Field Name")
        sizer.Add(self._list, 1, wx.EXPAND | wx.ALL, 12)
        self.SetSizer(sizer)

    def load(self, columns: List[ColumnInfo]) -> None:
        self._list.DeleteAllItems()
        for row, col in enumerate(columns):
            self._list.InsertItem(row, col.name)
            self._list.SetItem(row, 1, col.type)
            self._list.SetItem(row, 2, col.constraints or "")
            self._list.SetItem(row, 3, col.default or "")
            self._list.SetItem(row, 4, col.comment or "")

    def clear(self) -> None:
        self._list.DeleteAllItems()


class IndexesTab(wx.Panel):
    """Table indexes: name, kind, on-disk size and the columns each one
    covers. Clicking a column header sorts by it (again to reverse; Size
    starts largest-first and unknown sizes always sort last); the choice
    is kept while browsing other tables. Double-click / Enter / right-click
    > "View Index Details…" opens `IndexDetailsDialog` with everything the
    driver knows about the index, including its CREATE statement."""

    _COL_NAME, _COL_KIND, _COL_SIZE, _COL_COLUMNS = range(4)

    def __init__(self, parent: wx.Window, repository: DatasourceRepository, task_manager: TaskManager) -> None:
        super().__init__(parent)
        self._repository = repository
        self._task_manager = task_manager
        self._datasource: Optional[Datasource] = None
        self._table: Optional[DbObject] = None
        self._indexes: List[IndexInfo] = []  # in the driver's order
        self._sort_col: Optional[int] = None  # None = the driver's order
        self._sort_ascending = True

        sizer = wx.BoxSizer(wx.VERTICAL)
        self._list = wx.ListCtrl(self, style=wx.LC_REPORT | wx.BORDER_SUNKEN)
        self._list.InsertColumn(self._COL_NAME, "Index", width=220)
        self._list.InsertColumn(self._COL_KIND, "Kind", width=140)
        self._list.InsertColumn(self._COL_SIZE, "Size", format=wx.LIST_FORMAT_RIGHT, width=100)
        self._list.InsertColumn(self._COL_COLUMNS, "Columns", width=320)
        self._list.Bind(wx.EVT_LIST_COL_CLICK, self._on_col_click)
        self._list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda evt: self._open_details(evt.GetIndex()))
        self._list.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self._on_right_click)
        sizer.Add(self._list, 1, wx.EXPAND | wx.ALL, 12)
        self.SetSizer(sizer)

    def load(self, datasource: Datasource, table: DbObject, indexes: List[IndexInfo]) -> None:
        self._datasource = datasource
        self._table = table
        self._indexes = list(indexes)
        self._populate()

    def clear(self) -> None:
        self._datasource = None
        self._table = None
        self._indexes = []
        self._list.DeleteAllItems()

    def _populate(self) -> None:
        self._list.Freeze()
        try:
            self._list.DeleteAllItems()
            for row, index in enumerate(self._sorted_indexes()):
                self._list.InsertItem(row, index.name)
                self._list.SetItem(row, self._COL_KIND, index.kind)
                size = "" if index.size_bytes is None else format_size(index.size_bytes)
                self._list.SetItem(row, self._COL_SIZE, size)
                self._list.SetItem(row, self._COL_COLUMNS, ", ".join(index.columns))
        finally:
            self._list.Thaw()
        if self._sort_col is None:
            self._list.RemoveSortIndicator()
        else:
            self._list.ShowSortIndicator(self._sort_col, self._sort_ascending)

    def _sorted_indexes(self) -> List[IndexInfo]:
        if self._sort_col is None:
            return self._indexes
        if self._sort_col == self._COL_SIZE:
            # Unknown sizes stay at the bottom whichever way round.
            known = [i for i in self._indexes if i.size_bytes is not None]
            unknown = [i for i in self._indexes if i.size_bytes is None]
            known.sort(key=lambda i: i.size_bytes, reverse=not self._sort_ascending)
            return known + unknown
        text = {
            self._COL_NAME: lambda i: i.name,
            self._COL_KIND: lambda i: i.kind,
            self._COL_COLUMNS: lambda i: ", ".join(i.columns),
        }[self._sort_col]
        return sorted(self._indexes, key=lambda i: text(i).lower(), reverse=not self._sort_ascending)

    def _on_col_click(self, event: wx.ListEvent) -> None:
        col = event.GetColumn()
        if col < 0:
            return
        if col == self._sort_col:
            self._sort_ascending = not self._sort_ascending
        else:
            self._sort_col = col
            self._sort_ascending = col != self._COL_SIZE  # biggest first is the useful start
        self._populate()

    def _on_right_click(self, event: wx.ListEvent) -> None:
        row = event.GetIndex()
        if row == wx.NOT_FOUND:
            return
        menu = wx.Menu()
        details_item = menu.Append(wx.ID_ANY, "View Index Details…")
        copy_item = menu.Append(wx.ID_ANY, "Copy Index Name")
        menu.Bind(wx.EVT_MENU, lambda evt: self._open_details(row), details_item)
        menu.Bind(wx.EVT_MENU, lambda evt: _copy_to_clipboard(self._list.GetItemText(row, 0)), copy_item)
        self._list.PopupMenu(menu)
        menu.Destroy()

    def _open_details(self, row: int) -> None:
        if row == wx.NOT_FOUND or self._datasource is None or self._table is None:
            return
        if self._task_manager.is_busy():
            wx.MessageBox(
                "Another task is still running. Wait for it to finish (or cancel it) and try again.",
                "Index Details",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )
            return
        dialog = IndexDetailsDialog(
            self,
            self._repository,
            self._task_manager,
            self._datasource,
            self._table.name,
            self._list.GetItemText(row, 0),
            schema=self._table.schema,
        )
        dialog.ShowModal()
        dialog.Destroy()


class DataTab(wx.Panel):
    """Table data view: thin wrapper around `QueryResultPanel` (filter/sort/
    pagination pushed down into SQL via `TableQuerySource`) that adds the
    `TableMetadataCache` check for a table's *default* view (page 0, no
    filter, no sort) - see `TableMetadataCache` for why that one exact query
    is worth remembering across table switches while everything else always
    queries live."""

    def __init__(
        self,
        parent: wx.Window,
        repository: DatasourceRepository,
        task_manager: TaskManager,
        cache: TableMetadataCache,
    ) -> None:
        super().__init__(parent)
        self._repository = repository
        self._task_manager = task_manager
        self._cache = cache
        self._datasource: Optional[Datasource] = None
        self._table: Optional[DbObject] = None

        sizer = wx.BoxSizer(wx.VERTICAL)
        self._panel = QueryResultPanel(self, task_manager)
        sizer.Add(self._panel, 1, wx.EXPAND)
        self.SetSizer(sizer)

    def load(self, datasource: Datasource, table: DbObject) -> None:
        self._datasource = datasource
        self._table = table
        source = TableQuerySource(self._repository, datasource, table.name, table.schema)
        label = f"{datasource.name}.{table.name}"

        cached_columns = self._cache.get_columns(datasource, table)
        cached_data = self._cache.get_data(datasource, table)
        if cached_columns is not None and cached_data is not None:
            # Both this table's schema AND its default view are cached - no
            # driver round-trip at all, not even a "Querying" task.
            self._panel.load([c.name for c in cached_columns], source, initial=cached_data)
            return

        if cached_columns is not None:
            self._panel.load(
                [c.name for c in cached_columns],
                source,
                error_title="Load table",
                error_message=f'Could not load data for "{table.name}"',
                task_label=f"Querying: {label}",
                on_first_result=lambda total_records, result: self._cache.set_data(
                    datasource, table, total_records, result
                ),
            )
            return

        def on_success(columns: List[ColumnInfo]) -> None:
            if datasource is not self._datasource or table != self._table:
                return  # a different table was selected before this came back
            self._cache.set_columns(datasource, table, columns)
            # Deferred via CallAfter: this callback runs before TaskManager
            # resets itself back to IDLE (that happens right after this
            # returns) - calling self._panel.load (which starts another
            # task) synchronously here would find it still marked busy and
            # be silently ignored.
            wx.CallAfter(
                self._panel.load,
                [c.name for c in columns],
                source,
                error_title="Load table",
                error_message=f'Could not load data for "{table.name}"',
                task_label=f"Querying: {label}",
                on_first_result=lambda total_records, result: self._cache.set_data(
                    datasource, table, total_records, result
                ),
            )

        def on_error(exc: Exception) -> None:
            wx.MessageBox(
                f"Could not load columns for \"{table.name}\":\n\n{exc}", "Load table", wx.OK | wx.ICON_ERROR, self
            )

        self._task_manager.run_when_idle(
            "table-columns",
            label=f"Loading columns: {label}",
            work=lambda: self._repository.list_columns(datasource, table.name, table.schema),
            on_success=on_success,
            on_error=on_error,
        )

    def clear(self) -> None:
        self._datasource = None
        self._table = None
        self._panel.clear()


class TableDetailPanel(wx.Panel):
    """Fields / Data / Indexes tabs for whichever table, view or
    materialized view is selected, followed by the driver's detail tabs
    for that kind (Properties, Constraints, Foreign Keys, …, DDL - see
    `DetailPages`). Those extra tabs are only queried when the user
    actually switches to one of them."""

    _FIXED_PAGES = 3  # Fields, Data, Indexes

    def __init__(
        self,
        parent: wx.Window,
        repository: DatasourceRepository,
        task_manager: TaskManager,
        cache: TableMetadataCache,
        details_cache: DetailsCache,
    ) -> None:
        super().__init__(parent)
        self._repository = repository
        self._task_manager = task_manager
        self._cache = cache
        self._details_cache = details_cache
        self._datasource: Optional[Datasource] = None
        self._table: Optional[DbObject] = None
        self._details_requested_for: Optional[Tuple[Optional[int], DbObject]] = None

        self._notebook = notebook = wx.Notebook(self)
        self._fields_tab = FieldsTab(notebook)
        self._data_tab = DataTab(notebook, repository, task_manager, cache)
        self._indexes_tab = IndexesTab(notebook, repository, task_manager)
        notebook.AddPage(self._fields_tab, "Fields")
        notebook.AddPage(self._data_tab, "Data")
        notebook.AddPage(self._indexes_tab, "Indexes")
        self._detail_pages = DetailPages(notebook, self._FIXED_PAGES)
        notebook.Bind(wx.EVT_NOTEBOOK_PAGE_CHANGED, self._on_page_changed)

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(notebook, 1, wx.EXPAND)
        self.SetSizer(sizer)

    def load_table(self, datasource: Datasource, table: DbObject) -> None:
        self.clear()
        self._datasource = datasource
        self._table = table
        self._details_requested_for = None
        self._detail_pages.set_tabs(self._repository.detail_tabs(datasource, table.kind))
        self._detail_pages.show_message("Loading…")
        self._maybe_load_details()

        cached_columns = self._cache.get_columns(datasource, table)
        cached_indexes = self._cache.get_indexes(datasource, table)
        if cached_columns is not None and cached_indexes is not None:
            self._fields_tab.load(cached_columns)
            self._indexes_tab.load(datasource, table, cached_indexes)
            self._data_tab.load(datasource, table)
            return

        def on_success(payload: Tuple[List[ColumnInfo], List[IndexInfo]]) -> None:
            if datasource is not self._datasource or table != self._table:
                return  # another object was selected meanwhile
            columns, indexes = payload
            self._cache.set_columns(datasource, table, columns)
            self._cache.set_indexes(datasource, table, indexes)
            self._fields_tab.load(columns)
            self._indexes_tab.load(datasource, table, indexes)
            # Deferred via CallAfter - see DataTab.load's comment: TaskManager
            # hasn't reset itself back to IDLE yet at this point in the
            # callback, so calling it synchronously would be ignored.
            wx.CallAfter(self._data_tab.load, datasource, table)

        def on_error(exc: Exception) -> None:
            if datasource is self._datasource and table == self._table:
                wx.MessageBox(
                    f"Could not load \"{table.name}\":\n\n{describe_load_error(exc)}",
                    "Load table",
                    wx.OK | wx.ICON_ERROR,
                    self,
                )

        self._task_manager.run_when_idle(
            "table-load",
            label=f"Loading {KIND_SINGULAR.get(table.kind, table.kind).lower()}: {datasource.name}.{table.name}",
            work=lambda: (
                self._repository.list_columns(datasource, table.name, table.schema),
                self._repository.list_indexes(datasource, table.name, table.schema),
            ),
            on_success=on_success,
            on_error=on_error,
        )

    def _on_page_changed(self, event: wx.BookCtrlEvent) -> None:
        event.Skip()
        if event.GetEventObject() is self._notebook:  # not a nested book's event bubbling up
            self._maybe_load_details()

    def _maybe_load_details(self) -> None:
        """Fetch the selected object's details once, the first time one of
        the detail tabs is (or already was) on screen."""
        datasource, table = self._datasource, self._table
        if datasource is None or table is None:
            return
        if not self._detail_pages.owns(self._notebook.GetSelection()):
            return
        if self._details_requested_for == (datasource.id, table):
            return
        self._details_requested_for = (datasource.id, table)
        load_details(
            self._task_manager,
            self._repository,
            self._details_cache,
            datasource,
            table,
            self._detail_pages,
            is_current=lambda: self._datasource is datasource and self._table == table,
            queue_key="table-details",
        )

    def clear(self) -> None:
        self._datasource = None
        self._table = None
        self._fields_tab.clear()
        self._indexes_tab.clear()
        self._data_tab.clear()


class _NavNode:
    """What a tree item stands for."""

    def __init__(self, kind: str, schema: Optional[str] = None, folder: Optional[str] = None, obj: Optional[DbObject] = None):
        self.kind = kind  # "schema" | "folder" | "object" | "placeholder"
        self.schema = schema
        self.folder = folder  # object kind of a folder node
        self.obj = obj


class ObjectsTab(wx.Panel):
    """The "Objects" tab: a lazily-loaded tree of the datasource's schemas
    and, per schema, one folder per object kind the driver supports
    (Tables, Views, Functions, …), with the selected object's details on
    the right - `TableDetailPanel` for relations, `ObjectInfoPanel` for
    everything else.

    Only the default schema's objects are fetched on connect; other
    schemas load the first time they are expanded. A datasource with a
    single schema (sqlite, csv/json, mysql, or postgres with only
    `public` visible) skips the schema level. System schemas (pg_catalog,
    information_schema, …) are hidden unless Preferences > "Show system
    schemas" is on."""

    _IMG_SCHEMA, _IMG_FOLDER, _IMG_FOLDER_OPEN, _IMG_OBJECT = range(4)

    def __init__(
        self,
        parent: wx.Window,
        repository: DatasourceRepository,
        task_manager: TaskManager,
        cache: TableMetadataCache,
        details_cache: DetailsCache,
        get_show_system_schemas: Callable[[], bool],
        on_loaded: Callable[[Datasource, List[str]], None],
    ) -> None:
        super().__init__(parent)
        self._repository = repository
        self._task_manager = task_manager
        self._cache = cache
        self._get_show_system_schemas = get_show_system_schemas
        self._on_loaded = on_loaded
        self._datasource: Optional[Datasource] = None
        self._schemas: List[str] = []
        self._default_schema: Optional[str] = None
        self._loading_schemas: set = set()
        self._selected_obj: Optional[DbObject] = None
        self._rebuilding = False

        body = wx.BoxSizer(wx.HORIZONTAL)

        left = wx.BoxSizer(wx.VERTICAL)
        self._search = wx.SearchCtrl(self, size=(260, -1), style=wx.TE_PROCESS_ENTER)
        self._search.SetDescriptiveText("Filter objects")
        self._search.ShowCancelButton(True)
        left.Add(self._search, 0, wx.EXPAND | wx.BOTTOM, 6)
        self._tree = wx.TreeCtrl(
            self, size=(260, -1), style=wx.TR_HIDE_ROOT | wx.TR_HAS_BUTTONS | wx.TR_LINES_AT_ROOT | wx.TR_SINGLE
        )
        icon_size = wx.Size(16, 16)
        images = wx.ImageList(16, 16)
        for art in (wx.ART_HARDDISK, wx.ART_FOLDER, wx.ART_FOLDER_OPEN, wx.ART_NORMAL_FILE):
            images.Add(wx.ArtProvider.GetBitmap(art, wx.ART_OTHER, icon_size))
        self._tree.AssignImageList(images)
        left.Add(self._tree, 1, wx.EXPAND)
        body.Add(left, 0, wx.EXPAND | wx.RIGHT, 12)

        self._book = wx.Simplebook(self)
        self._table_panel = TableDetailPanel(self._book, repository, task_manager, cache, details_cache)
        self._info_panel = ObjectInfoPanel(self._book, repository, task_manager, details_cache)
        self._message = MessagePanel(self._book)
        self._book.AddPage(self._table_panel, "table")
        self._book.AddPage(self._info_panel, "object")
        self._book.AddPage(self._message, "message")
        self._book.SetSelection(2)
        body.Add(self._book, 1, wx.EXPAND)

        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(body, 1, wx.EXPAND | wx.ALL, 12)
        self.SetSizer(outer)

        self._tree.Bind(wx.EVT_TREE_SEL_CHANGED, self._on_selection_changed)
        self._tree.Bind(wx.EVT_TREE_ITEM_EXPANDING, self._on_expanding)
        self._tree.Bind(wx.EVT_TREE_ITEM_MENU, self._on_item_menu)
        self._search.Bind(wx.EVT_TEXT, lambda evt: self._rebuild_tree())
        self._search.Bind(wx.EVT_SEARCHCTRL_CANCEL_BTN, lambda evt: self._search.SetValue(""))

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------
    def load_datasource(self, datasource: Datasource) -> None:
        self._datasource = datasource
        self._schemas = []
        self._default_schema = None
        self._loading_schemas = set()
        self._selected_obj = None
        self._tree.DeleteAllItems()
        self._table_panel.clear()
        self._info_panel.clear()
        self._show_message("Loading…")

        cached = self._cache.get_schemas(datasource)
        if cached is not None:
            schemas, default = cached
            objects = self._cache.get_objects(datasource, default)
            if objects is not None:
                self._on_navigation_loaded(datasource, schemas, default)
                return

        include_system = self._get_show_system_schemas()

        def work() -> Tuple[List[str], str, Dict[str, List[DbObject]]]:
            schemas, default = self._repository.list_schemas(datasource, include_system)
            objects = self._repository.list_objects(datasource, default, include_system) if default in schemas else {}
            return schemas, default, objects

        def on_success(payload) -> None:
            schemas, default, objects = payload
            self._cache.set_schemas(datasource, schemas, default)
            self._cache.set_objects(datasource, default, objects)
            if datasource is not self._datasource:
                return  # the user connected to a different datasource before this came back
            # Deferred via CallAfter - selecting the first table starts
            # another task, and TaskManager isn't IDLE yet inside on_success.
            wx.CallAfter(self._on_navigation_loaded, datasource, schemas, default)

        def on_error(exc: Exception) -> None:
            if datasource is self._datasource:
                self._show_message(f'Could not load "{datasource.name}".\n\n{describe_load_error(exc)}', is_error=True)
                wx.MessageBox(
                    f'Could not load objects for "{datasource.name}":\n\n{exc}',
                    "Load datasource",
                    wx.OK | wx.ICON_ERROR,
                    self,
                )

        self._task_manager.run_when_idle(
            "navigation",
            label=f"Loading objects: {datasource.name}",
            work=work,
            on_success=on_success,
            on_error=on_error,
        )

    def _on_navigation_loaded(self, datasource: Datasource, schemas: List[str], default: str) -> None:
        if datasource is not self._datasource:
            return
        self._schemas = schemas
        self._default_schema = default
        self._rebuild_tree()
        default_objects = self._cache.get_objects(datasource, default) or {}
        tables = default_objects.get("table", [])
        if tables:
            self._select_object(tables[0])
        else:
            self._show_message(self._summary_text(default, default_objects))
        self._on_loaded(datasource, [t.name for t in tables])

    def reload(self, report_missing: bool = True) -> None:
        """Re-fetch the tree from the datasource (the caller has already
        invalidated the caches) while keeping the user where they were:
        the selected object stays selected - and so the same Fields/Data/
        Indexes/... tab stays shown, with fresh content - and expanded
        schemas/folders stay expanded. The current view and tree are left
        on screen until the new listing arrives. If the selected object no
        longer exists the user is told so (when `report_missing`) instead
        of silently landing on some other table; a connection error is
        reported the same way as on connect."""
        datasource = self._datasource
        if datasource is None:
            return
        if not self._schemas:  # the initial load never succeeded - nothing to keep
            self.load_datasource(datasource)
            return
        selected = self._selected_obj
        expanded = self._expanded_keys()
        # Re-fetch every schema the user had opened, plus the selected
        # object's, so the tree comes back the same and the selection can
        # be checked against fresh data.
        wanted = {key[1] for key in expanded if key[1] is not None}
        if selected is not None:
            wanted.add(selected.schema)
        include_system = self._get_show_system_schemas()

        def work() -> Tuple[List[str], str, Dict[str, Dict[str, List[DbObject]]]]:
            schemas, default = self._repository.list_schemas(datasource, include_system)
            objects = {
                schema: self._repository.list_objects(datasource, schema, include_system)
                for schema in [default, *sorted(wanted - {default})]
                if schema in schemas
            }
            return schemas, default, objects

        def on_success(payload) -> None:
            schemas, default, objects = payload
            self._cache.set_schemas(datasource, schemas, default)
            for schema, schema_objects in objects.items():
                self._cache.set_objects(datasource, schema, schema_objects)
            if datasource is not self._datasource:
                return
            wx.CallAfter(self._on_reloaded, datasource, schemas, default, selected, report_missing)

        def on_error(exc: Exception) -> None:
            if datasource is not self._datasource:
                return
            self._selected_obj = None
            self._table_panel.clear()
            self._info_panel.clear()
            self._show_message(f'Could not reload "{datasource.name}".\n\n{describe_load_error(exc)}', is_error=True)
            wx.MessageBox(
                f'Could not reload "{datasource.name}":\n\n{exc}',
                "Reload",
                wx.OK | wx.ICON_ERROR,
                self,
            )

        self._task_manager.run_when_idle(
            "navigation",
            label=f"Reloading objects: {datasource.name}",
            work=work,
            on_success=on_success,
            on_error=on_error,
        )

    def _on_reloaded(
        self,
        datasource: Datasource,
        schemas: List[str],
        default: str,
        selected: Optional[DbObject],
        report_missing: bool,
    ) -> None:
        if datasource is not self._datasource:
            return
        self._schemas = schemas
        self._default_schema = default
        self._loading_schemas = set()
        # Forget the selection so re-selecting the same object reloads it
        # (`_show_object` skips the object that's already shown).
        self._selected_obj = None
        self._rebuild_tree()
        default_objects = self._cache.get_objects(datasource, default) or {}
        self._on_loaded(datasource, [t.name for t in default_objects.get("table", [])])

        if selected is None:
            self._show_message(self._summary_text(default, default_objects))
            return
        schema_objects = self._cache.get_objects(datasource, selected.schema) or {}
        if selected in schema_objects.get(selected.kind, []):
            self._select_object(selected)
            return

        self._table_panel.clear()
        self._info_panel.clear()
        kind = KIND_SINGULAR.get(selected.kind, selected.kind).lower()
        where = "" if self._flat() else f' in schema "{selected.schema}"'
        message = f'The {kind} "{selected.display}"{where} no longer exists.'
        self._show_message(message, is_error=True)
        if report_missing:
            wx.MessageBox(message, "Reload", wx.OK | wx.ICON_WARNING, self)

    def _load_schema(self, schema: str) -> None:
        datasource = self._datasource
        if datasource is None or schema in self._loading_schemas:
            return
        self._loading_schemas.add(schema)
        include_system = self._get_show_system_schemas()

        def on_success(objects: Dict[str, List[DbObject]]) -> None:
            self._cache.set_objects(datasource, schema, objects)
            if datasource is self._datasource:
                self._loading_schemas.discard(schema)
                self._rebuild_tree(expand_schema=schema)

        def on_error(exc: Exception) -> None:
            if datasource is self._datasource:
                self._loading_schemas.discard(schema)
                item = self._find_schema_item(schema)
                if item is not None and item.IsOk():
                    self._tree.DeleteChildren(item)
                    self._tree.AppendItem(item, "Could not load - see message", data=_NavNode("placeholder", schema))
                self._show_message(f'Could not load schema "{schema}".\n\n{describe_load_error(exc)}', is_error=True)

        self._task_manager.run_when_idle(
            f"schema:{schema}",
            label=f"Loading schema: {datasource.name}.{schema}",
            work=lambda: self._repository.list_objects(datasource, schema, include_system),
            on_success=on_success,
            on_error=on_error,
        )

    # ------------------------------------------------------------------
    # Tree
    # ------------------------------------------------------------------
    def _flat(self) -> bool:
        return len(self._schemas) == 1

    def _rebuild_tree(self, expand_schema: Optional[str] = None) -> None:
        """Rebuild the whole tree from the cache, applying the filter text
        and keeping expanded schemas/folders and the selection."""
        datasource = self._datasource
        if datasource is None or not self._schemas:
            return
        needle = self._search.GetValue().strip().lower()
        expanded = self._expanded_keys()
        if expand_schema:
            expanded.add(("schema", expand_schema, None))
        selected = self._selected_obj

        self._rebuilding = True
        self._tree.Freeze()
        try:
            self._tree.DeleteAllItems()
            root = self._tree.AddRoot("")
            select_item = None
            for schema in self._schemas:
                objects = self._cache.get_objects(datasource, schema)
                if self._flat():
                    parent = root
                else:
                    parent = self._tree.AppendItem(root, schema, self._IMG_SCHEMA, data=_NavNode("schema", schema))
                    if objects is None:
                        self._tree.AppendItem(parent, "Loading…", data=_NavNode("placeholder", schema))
                        continue
                for kind in self._repository.object_kinds(datasource):
                    items = (objects or {}).get(kind, [])
                    if needle:
                        items = [o for o in items if needle in o.display.lower()]
                        if not items:
                            continue
                    folder = self._tree.AppendItem(
                        parent,
                        f"{KIND_LABELS.get(kind, kind)} ({len(items)})",
                        self._IMG_FOLDER,
                        data=_NavNode("folder", schema, folder=kind),
                    )
                    self._tree.SetItemImage(folder, self._IMG_FOLDER_OPEN, wx.TreeItemIcon_Expanded)
                    for obj in items:
                        item = self._tree.AppendItem(folder, obj.display, self._IMG_OBJECT, data=_NavNode("object", schema, obj=obj))
                        if obj == selected:
                            select_item = item
                    if needle or ("folder", schema, kind) in expanded or (
                        kind == "table" and schema == self._default_schema and not expanded
                    ):
                        self._tree.Expand(folder)
                if not self._flat() and (needle or ("schema", schema, None) in expanded or (schema == self._default_schema and not expanded)):
                    self._tree.Expand(parent)
            if select_item is not None:
                self._tree.SelectItem(select_item)
                self._tree.EnsureVisible(select_item)
        finally:
            self._tree.Thaw()
            self._rebuilding = False

    def _expanded_keys(self) -> set:
        keys = set()
        root = self._tree.GetRootItem()
        if not root.IsOk():
            return keys

        def walk(item):
            child, cookie = self._tree.GetFirstChild(item)
            while child.IsOk():
                node = self._tree.GetItemData(child)
                if node is not None and node.kind in ("schema", "folder") and self._tree.IsExpanded(child):
                    keys.add((node.kind, node.schema, node.folder))
                if self._tree.ItemHasChildren(child):
                    walk(child)
                child, cookie = self._tree.GetNextChild(item, cookie)

        walk(root)
        return keys

    def _find_schema_item(self, schema: str):
        root = self._tree.GetRootItem()
        if not root.IsOk():
            return None
        child, cookie = self._tree.GetFirstChild(root)
        while child.IsOk():
            node = self._tree.GetItemData(child)
            if node is not None and node.kind == "schema" and node.schema == schema:
                return child
            child, cookie = self._tree.GetNextChild(root, cookie)
        return None

    def _on_expanding(self, event: wx.TreeEvent) -> None:
        node = self._tree.GetItemData(event.GetItem())
        if node is not None and node.kind == "schema" and self._datasource is not None:
            if self._cache.get_objects(self._datasource, node.schema) is None:
                self._load_schema(node.schema)
        event.Skip()

    def _select_object(self, obj: DbObject) -> None:
        """Select `obj` in the tree (and so show it)."""
        self._selected_obj = None
        root = self._tree.GetRootItem()

        def find(item):
            child, cookie = self._tree.GetFirstChild(item)
            while child.IsOk():
                node = self._tree.GetItemData(child)
                if node is not None and node.kind == "object" and node.obj == obj:
                    return child
                found = find(child) if self._tree.ItemHasChildren(child) else None
                if found is not None:
                    return found
                child, cookie = self._tree.GetNextChild(item, cookie)
            return None

        item = find(root) if root.IsOk() else None
        if item is not None:
            self._tree.SelectItem(item)
            self._tree.EnsureVisible(item)
        # No-op if the selection event above already showed it; covers the
        # item being filtered out, or already selected (no event fired).
        self._show_object(obj)

    def _on_selection_changed(self, event: wx.TreeEvent) -> None:
        if self._rebuilding:
            return
        item = event.GetItem()
        node = self._tree.GetItemData(item) if item.IsOk() else None
        if node is None or self._datasource is None:
            return
        if node.kind == "object":
            self._show_object(node.obj)
        elif node.kind == "folder":
            self._selected_obj = None
            objects = self._cache.get_objects(self._datasource, node.schema) or {}
            count = len(objects.get(node.folder, []))
            label = KIND_LABELS.get(node.folder, node.folder).lower()
            where = "" if self._flat() else f' in schema "{node.schema}"'
            self._show_message(f"{count} {label}{where}.\n\nSelect one in the tree to see its details.")
        elif node.kind == "schema":
            self._selected_obj = None
            objects = self._cache.get_objects(self._datasource, node.schema)
            self._show_message(self._summary_text(node.schema, objects))

    def _summary_text(self, schema: str, objects: Optional[Dict[str, List[DbObject]]]) -> str:
        if objects is None:
            return f'Schema "{schema}" - expand it to load its objects.'
        parts = [
            f"{len(objects.get(kind, []))} {KIND_LABELS.get(kind, kind).lower()}"
            for kind in self._repository.object_kinds(self._datasource)
        ]
        return f'Schema "{schema}": ' + ", ".join(parts) + "."

    def _show_object(self, obj: Optional[DbObject]) -> None:
        if obj is None or self._datasource is None or obj == self._selected_obj:
            return
        self._selected_obj = obj
        if obj.kind in RELATION_KINDS:
            self._book.SetSelection(0)
            self._table_panel.load_table(self._datasource, obj)
        else:
            self._book.SetSelection(1)
            self._info_panel.load(self._datasource, obj)

    def _show_message(self, message: str, is_error: bool = False) -> None:
        self._message.set_message(message, is_error)
        self._book.SetSelection(2)

    def _on_item_menu(self, event: wx.TreeEvent) -> None:
        item = event.GetItem()
        node = self._tree.GetItemData(item) if item.IsOk() else None
        if node is None or self._datasource is None:
            return
        menu = wx.Menu()
        if node.kind == "object":
            obj = node.obj
            name_item = menu.Append(wx.ID_ANY, "Copy Name")
            menu.Bind(wx.EVT_MENU, lambda evt: _copy_to_clipboard(obj.name), name_item)
            qualified = self._repository.qualified_name(self._datasource, obj.schema, obj.name)
            qualified_item = menu.Append(wx.ID_ANY, "Copy Qualified Name")
            menu.Bind(wx.EVT_MENU, lambda evt: _copy_to_clipboard(qualified), qualified_item)
            if obj.kind in RELATION_KINDS:
                select_sql = f"SELECT * FROM {qualified}"
                select_item = menu.Append(wx.ID_ANY, "Copy SELECT Statement")
                menu.Bind(wx.EVT_MENU, lambda evt: _copy_to_clipboard(select_sql), select_item)
        elif node.kind == "schema":
            schema = node.schema
            name_item = menu.Append(wx.ID_ANY, "Copy Schema Name")
            menu.Bind(wx.EVT_MENU, lambda evt: _copy_to_clipboard(schema), name_item)
        else:
            return
        self._tree.PopupMenu(menu)
        menu.Destroy()


class ScriptsTab(wx.Panel):
    """Scripts belonging to the current datasource: list/create/rename/
    delete saved SQL scripts, edit their content in a syntax-highlighted
    editor, and run either the whole script or just the selected statement
    against the datasource - results render in the same `QueryResultPanel`
    the Data tab uses, backed by a `StaticQuerySource` since a script's SQL
    can be a join/aggregate/DDL statement rather than a plain
    `SELECT * FROM <table>`, so filter/sort/pagination run in Python over
    the already-fetched rows instead of being pushed down into SQL.

    Edits are not persisted until an explicit Save (or the exit "Save All"
    flow) - switching to another script, or to another datasource entirely,
    only stashes the in-progress text in `_pending_edits` (keyed by script
    id, surviving datasource switches) so several scripts across different
    datasources can be "unsaved" at once, which the app-exit confirmation
    needs to be able to list and act on."""

    def __init__(
        self,
        parent: wx.Window,
        script_repository: ScriptRepository,
        datasource_repository: DatasourceRepository,
        task_manager: TaskManager,
    ) -> None:
        super().__init__(parent)
        self._script_repository = script_repository
        self._datasource_repository = datasource_repository
        self._task_manager = task_manager
        self._datasource: Optional[Datasource] = None
        self._scripts: List[Script] = []
        self._current_script: Optional[Script] = None
        self._pending_edits: Dict[int, str] = {}

        outer = wx.BoxSizer(wx.HORIZONTAL)

        left = wx.BoxSizer(wx.VERTICAL)
        left.Add(wx.StaticText(self, label="Scripts"), 0, wx.BOTTOM, 4)
        self._list = wx.ListBox(self, choices=[], size=(200, -1))
        left.Add(self._list, 1, wx.EXPAND | wx.BOTTOM, 8)
        list_btns = wx.BoxSizer(wx.HORIZONTAL)
        self._new_btn = wx.Button(self, label="New")
        self._rename_btn = wx.Button(self, label="Rename")
        self._delete_btn = wx.Button(self, label="Delete")
        list_btns.Add(self._new_btn, 0, wx.RIGHT, 4)
        list_btns.Add(self._rename_btn, 0, wx.RIGHT, 4)
        list_btns.Add(self._delete_btn, 0)
        left.Add(list_btns, 0)
        outer.Add(left, 0, wx.EXPAND | wx.ALL, 12)

        right = wx.BoxSizer(wx.VERTICAL)
        toolbar = wx.BoxSizer(wx.HORIZONTAL)
        self._save_btn = wx.Button(self, label="Save")
        self._run_all_btn = wx.Button(self, label="Run All")
        self._run_selected_btn = wx.Button(self, label="Run Selected")
        toolbar.Add(self._save_btn, 0, wx.RIGHT, 8)
        toolbar.Add(self._run_all_btn, 0, wx.RIGHT, 8)
        toolbar.Add(self._run_selected_btn, 0)
        right.Add(toolbar, 0, wx.EXPAND | wx.BOTTOM, 8)

        splitter = wx.SplitterWindow(self, style=wx.SP_LIVE_UPDATE)
        self._editor = SqlEditor(splitter)
        self._result_panel = QueryResultPanel(splitter)
        splitter.SplitHorizontally(self._editor, self._result_panel)
        splitter.SetSashGravity(0.4)
        splitter.SetMinimumPaneSize(80)
        right.Add(splitter, 1, wx.EXPAND)

        outer.Add(right, 1, wx.EXPAND | wx.TOP | wx.RIGHT | wx.BOTTOM, 12)
        self.SetSizer(outer)

        self._list.Bind(wx.EVT_LISTBOX, self._on_script_selected)
        self._new_btn.Bind(wx.EVT_BUTTON, self._on_new)
        self._rename_btn.Bind(wx.EVT_BUTTON, self._on_rename)
        self._delete_btn.Bind(wx.EVT_BUTTON, self._on_delete)
        self._save_btn.Bind(wx.EVT_BUTTON, self._on_save)
        self._run_all_btn.Bind(wx.EVT_BUTTON, self._on_run_all)
        self._run_selected_btn.Bind(wx.EVT_BUTTON, self._on_run_selected)

        self._editor.clear_and_disable()
        self._task_manager.subscribe(lambda status, label: self._update_button_states())
        self._update_button_states()

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------
    def load_datasource(self, datasource: Datasource, tables: Optional[List[str]] = None) -> None:
        self._capture_current_edits()
        self._datasource = datasource
        self._ensure_default_script(tables or [])
        self._reload_scripts(select_id=None)

    def clear(self) -> None:
        self._capture_current_edits()
        self._datasource = None
        self._scripts = []
        self._current_script = None
        self._list.Set([])
        self._editor.clear_and_disable()
        self._result_panel.clear()
        self._update_button_states()

    def _ensure_default_script(self, tables: List[str]) -> None:
        """If this datasource has no scripts yet, seed it with one so the
        user always lands on something runnable rather than an empty list."""
        if self._datasource is None or self._script_repository.list(self._datasource.id):
            return
        table_name = tables[0] if tables else "table_name"
        self._script_repository.create(
            Script(
                id=None,
                name="script 1",
                content=f"select * from {table_name}",
                profile_id=self._datasource.profile_id,
                datasource_id=self._datasource.id,
            )
        )

    def _reload_scripts(self, select_id: Optional[int]) -> None:
        self._scripts = self._script_repository.list(self._datasource.id) if self._datasource else []
        self._list.Set([s.name for s in self._scripts])
        index = wx.NOT_FOUND
        if select_id is not None:
            index = next((i for i, s in enumerate(self._scripts) if s.id == select_id), wx.NOT_FOUND)
        elif self._datasource is not None and self._datasource.last_script_id is not None:
            index = next(
                (i for i, s in enumerate(self._scripts) if s.id == self._datasource.last_script_id), wx.NOT_FOUND
            )
        if index == wx.NOT_FOUND and self._scripts:
            index = 0
        if index != wx.NOT_FOUND:
            self._list.SetSelection(index)
        self._load_selected()

    def _selected_script(self) -> Optional[Script]:
        index = self._list.GetSelection()
        if index == wx.NOT_FOUND:
            return None
        return self._scripts[index]

    def _load_selected(self) -> None:
        script = self._selected_script()
        self._current_script = script
        if script is None:
            self._editor.clear_and_disable()
        else:
            pending = self._pending_edits.get(script.id)
            if pending is not None:
                self._editor.load_content(pending, mark_dirty=True)
            else:
                self._editor.load_content(script.content)
            if self._datasource is not None:
                self._datasource_repository.set_last_script_id(self._datasource.id, script.id)
        self._result_panel.clear()
        self._update_button_states()

    def focus_script(self, script_id: int) -> None:
        """Select and load `script_id` in this datasource's list - used to
        bring an unsaved script into view (e.g. after the user cancels the
        exit confirmation)."""
        index = next((i for i, s in enumerate(self._scripts) if s.id == script_id), wx.NOT_FOUND)
        if index != wx.NOT_FOUND:
            self._list.SetSelection(index)
            self._load_selected()
        self._list.SetFocus()

    def _update_button_states(self) -> None:
        has_datasource = self._datasource is not None
        has_selection = self._current_script is not None
        # Running/Run Selected are also gated on the app-wide TaskManager,
        # not just this tab's own state - only one task (this script, an
        # export, ...) may run at a time anywhere in the app.
        can_run = has_selection and not self._task_manager.is_busy()
        self._new_btn.Enable(has_datasource)
        self._rename_btn.Enable(has_selection)
        self._delete_btn.Enable(has_selection)
        self._save_btn.Enable(has_selection)
        self._run_all_btn.Enable(can_run)
        self._run_selected_btn.Enable(can_run)

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _capture_current_edits(self) -> None:
        """Stash the editor's in-progress text for the current script into
        `_pending_edits` if it differs from what's saved - does not write to
        the database. Called whenever the editor is about to show something
        else (another script, another datasource, or being torn down)."""
        if self._current_script is not None and self._editor.GetModify():
            self._pending_edits[self._current_script.id] = self._editor.GetText()

    def _on_save(self, event: wx.CommandEvent) -> None:
        if self._current_script is None:
            return
        self._current_script.content = self._editor.GetText()
        self._script_repository.update(self._current_script)
        self._pending_edits.pop(self._current_script.id, None)
        self._editor.SetSavePoint()

    def _on_script_selected(self, event: wx.CommandEvent) -> None:
        self._capture_current_edits()
        self._load_selected()

    # ------------------------------------------------------------------
    # Unsaved scripts (used by MainFrame's exit confirmation)
    # ------------------------------------------------------------------
    def list_unsaved_scripts(self) -> List[Script]:
        self._capture_current_edits()
        scripts = []
        for script_id in self._pending_edits:
            script = self._script_repository.get(script_id)
            if script is not None:
                scripts.append(script)
        return scripts

    def save_all_unsaved_scripts(self) -> None:
        self._capture_current_edits()
        for script_id, content in list(self._pending_edits.items()):
            script = self._script_repository.get(script_id)
            if script is None:
                continue
            script.content = content
            self._script_repository.update(script)
        self._pending_edits.clear()
        if self._current_script is not None:
            self._editor.SetSavePoint()

    def discard_all_unsaved_scripts(self) -> None:
        self._pending_edits.clear()
        if self._current_script is not None:
            fresh = self._script_repository.get(self._current_script.id)
            if fresh is not None:
                self._current_script = fresh
                self._editor.load_content(fresh.content)

    # ------------------------------------------------------------------
    # Create / rename / delete
    # ------------------------------------------------------------------
    def _prompt_name(self, title: str, message: str, initial: str) -> Optional[str]:
        dlg = wx.TextEntryDialog(self, message, title, value=initial)
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return None
            return dlg.GetValue().strip()
        finally:
            dlg.Destroy()

    def _on_new(self, event: wx.CommandEvent) -> None:
        if self._datasource is None:
            return
        name = self._prompt_name("New script", "Script name:", "")
        if not name:
            return
        self._capture_current_edits()
        script = Script(
            id=None,
            name=name,
            content="",
            profile_id=self._datasource.profile_id,
            datasource_id=self._datasource.id,
        )
        created = self._script_repository.create(script)
        self._reload_scripts(select_id=created.id)

    def _on_rename(self, event: wx.CommandEvent) -> None:
        script = self._selected_script()
        if script is None:
            return
        name = self._prompt_name("Rename script", "Script name:", script.name)
        if not name or name == script.name:
            return
        script.name = name
        self._script_repository.update(script)
        self._reload_scripts(select_id=script.id)

    def _on_delete(self, event: wx.CommandEvent) -> None:
        script = self._selected_script()
        if script is None:
            return
        confirm = wx.MessageBox(
            f'Delete script "{script.name}"?', "Confirm delete", wx.YES_NO | wx.ICON_WARNING, self
        )
        if confirm != wx.YES:
            return
        self._script_repository.delete(script.id)
        self._pending_edits.pop(script.id, None)
        if self._current_script is not None and self._current_script.id == script.id:
            self._current_script = None
        self._reload_scripts(select_id=None)

    # ------------------------------------------------------------------
    # Running
    # ------------------------------------------------------------------
    def _on_run_all(self, event: wx.CommandEvent) -> None:
        self._execute(self._editor.GetText())

    def _on_run_selected(self, event: wx.CommandEvent) -> None:
        selected = self._editor.GetSelectedText().strip()
        if not selected:
            wx.MessageBox(
                "Select a single statement in the editor first.", "Run Selected", wx.OK | wx.ICON_WARNING, self
            )
            return
        self._execute(selected)

    def _execute(self, script_text: str) -> None:
        if self._datasource is None:
            return
        statements = _split_sql_statements(script_text)
        if not statements:
            wx.MessageBox("Nothing to run.", "Run", wx.OK | wx.ICON_WARNING, self)
            return

        datasource = self._datasource
        cancel_token = CancelToken()

        def work() -> Optional[QueryResult]:
            result = None
            for statement in statements:
                if cancel_token.is_cancelled:
                    break
                result = self._datasource_repository.execute_sql(datasource, statement, cancel_token=cancel_token)
            return result

        def on_success(result: Optional[QueryResult]) -> None:
            if result is not None:
                self._result_panel.load(result.columns, StaticQuerySource(result))

        def on_error(exc: Exception) -> None:
            wx.MessageBox(f"Query failed:\n\n{exc}", "Execution error", wx.OK | wx.ICON_ERROR, self)

        def on_cancelled() -> None:
            wx.MessageBox("Query cancelled.", "Run", wx.OK | wx.ICON_INFORMATION, self)

        started = self._task_manager.start(
            label=f"Run script on {datasource.name}",
            work=work,
            on_success=on_success,
            on_error=on_error,
            on_cancelled=on_cancelled,
            on_cancel_requested=cancel_token.cancel,
        )
        if not started:
            wx.MessageBox(
                "Another task is already running - wait for it to finish or cancel it first.",
                "Run",
                wx.OK | wx.ICON_WARNING,
                self,
            )


class ActionsTab(wx.Panel):
    """Export actions for the current datasource - both go through
    DatasourceRepository's export_to_parquet/export_schema_to_parquet, which
    work the same way regardless of datasource type (csv, json, postgres,
    ...)."""

    def __init__(self, parent: wx.Window, repository: DatasourceRepository, task_manager: TaskManager) -> None:
        super().__init__(parent)
        self._repository = repository
        self._task_manager = task_manager
        self._datasource: Optional[Datasource] = None

        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(wx.StaticText(self, label="Export"), 0, wx.ALL, 12)

        self._export_data_btn = wx.Button(self, label="Export as Parquet...")
        self._export_schema_btn = wx.Button(self, label="Export schema as Parquet...")
        outer.Add(self._export_data_btn, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        outer.Add(self._export_schema_btn, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        self.SetSizer(outer)

        self._export_data_btn.Bind(wx.EVT_BUTTON, self._on_export_data)
        self._export_schema_btn.Bind(wx.EVT_BUTTON, self._on_export_schema)
        self._task_manager.subscribe(lambda status, label: self._update_button_states())

    def load_datasource(self, datasource: Datasource) -> None:
        self._datasource = datasource
        self._update_button_states()

    def _update_button_states(self) -> None:
        # Export is also gated on the app-wide TaskManager, not just this
        # tab's own state - only one task (this export, a running script,
        # ...) may run at a time anywhere in the app.
        can_run = self._datasource is not None and not self._task_manager.is_busy()
        self._export_data_btn.Enable(can_run)
        self._export_schema_btn.Enable(can_run)

    def _start_or_warn(self, **start_kwargs) -> None:
        if not self._task_manager.start(**start_kwargs):
            wx.MessageBox(
                "Another task is already running - wait for it to finish or cancel it first.",
                "Export",
                wx.OK | wx.ICON_WARNING,
                self,
            )

    def _on_export_data(self, event: wx.CommandEvent) -> None:
        if self._datasource is None:
            return
        dlg = wx.DirDialog(self, "Choose a folder to export Parquet files into")
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return
            output_dir = dlg.GetPath()
        finally:
            dlg.Destroy()

        datasource = self._datasource
        cancel_token = CancelToken()

        def on_success(written: List[str]) -> None:
            wx.MessageBox(
                f"Exported {len(written)} table(s) to:\n\n{output_dir}",
                "Export as Parquet",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )

        def on_error(exc: Exception) -> None:
            wx.MessageBox(f"Export failed:\n\n{exc}", "Export as Parquet", wx.OK | wx.ICON_ERROR, self)

        def on_cancelled() -> None:
            wx.MessageBox("Export cancelled.", "Export as Parquet", wx.OK | wx.ICON_INFORMATION, self)

        self._start_or_warn(
            label=f"Export {datasource.name} as Parquet",
            work=lambda: self._repository.export_to_parquet(datasource, output_dir, cancel_token=cancel_token),
            on_success=on_success,
            on_error=on_error,
            on_cancelled=on_cancelled,
            on_cancel_requested=cancel_token.cancel,
        )

    def _on_export_schema(self, event: wx.CommandEvent) -> None:
        if self._datasource is None:
            return
        dlg = wx.FileDialog(
            self,
            "Save schema as Parquet",
            wildcard="Parquet files (*.parquet)|*.parquet",
            defaultFile=f"{self._datasource.name}_schema.parquet",
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        )
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return
            output_path = dlg.GetPath()
        finally:
            dlg.Destroy()
        if not output_path.lower().endswith(".parquet"):
            output_path += ".parquet"

        datasource = self._datasource
        cancel_token = CancelToken()

        def on_success(_: None) -> None:
            wx.MessageBox(
                f"Schema exported to:\n\n{output_path}",
                "Export schema as Parquet",
                wx.OK | wx.ICON_INFORMATION,
                self,
            )

        def on_error(exc: Exception) -> None:
            wx.MessageBox(f"Export failed:\n\n{exc}", "Export schema as Parquet", wx.OK | wx.ICON_ERROR, self)

        def on_cancelled() -> None:
            wx.MessageBox("Export cancelled.", "Export schema as Parquet", wx.OK | wx.ICON_INFORMATION, self)

        self._start_or_warn(
            label=f"Export {datasource.name} schema as Parquet",
            work=lambda: self._repository.export_schema_to_parquet(datasource, output_path, cancel_token=cancel_token),
            on_success=on_success,
            on_error=on_error,
            on_cancelled=on_cancelled,
            on_cancel_requested=cancel_token.cancel,
        )


class DataExplorePage(wx.Panel):
    """Reached via "Connect" on the Datasources screen (not a sidebar
    destination). Tabs:

    - "Objects": tree of schemas and their tables, views, functions,
      sequences, types, triggers, … with the selected object's Fields/
      Data/Indexes and/or Properties/Constraints/…/DDL on the right
      (`ObjectsTab`).
    - "Scripts": saved SQL scripts for the datasource.
    - "Server": server/instance-level views - settings, roles, sessions,
      locks, statistics (`ServerTab`).
    - "Actions": export (data or schema) to Parquet.

    Everything shown is read-only."""

    def __init__(
        self,
        parent: wx.Window,
        repository: DatasourceRepository,
        script_repository: ScriptRepository,
        task_manager: TaskManager,
        on_back: Callable[[], None],
        get_show_system_schemas: Callable[[], bool] = lambda: False,
    ) -> None:
        super().__init__(parent)
        self._repository = repository
        self._task_manager = task_manager
        self._on_back = on_back
        self._cache = TableMetadataCache()
        self._details_cache = DetailsCache()
        self._datasource: Optional[Datasource] = None
        self._scripts_loaded_for: Optional[Datasource] = None

        outer = wx.BoxSizer(wx.VERTICAL)

        header = wx.BoxSizer(wx.HORIZONTAL)
        self._back_btn = wx.Button(self, label="< Back to Datasources")
        header.Add(self._back_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        self._title_label = wx.StaticText(self, label="Data Explore")
        font = self._title_label.GetFont()
        font.MakeBold()
        self._title_label.SetFont(font)
        header.Add(self._title_label, 0, wx.ALIGN_CENTER_VERTICAL)
        header.AddStretchSpacer()
        self._reload_btn = wx.Button(self, label="Reload")
        self._reload_btn.SetToolTip("Discard cached objects, details and server views and re-fetch them from the datasource")
        self._reload_btn.Enable(False)
        header.Add(self._reload_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        outer.Add(header, 0, wx.EXPAND | wx.ALL, 12)

        self._notebook = notebook = wx.Notebook(self)

        self._objects_tab = ObjectsTab(
            notebook,
            repository,
            task_manager,
            self._cache,
            self._details_cache,
            get_show_system_schemas=get_show_system_schemas,
            on_loaded=self._on_objects_loaded,
        )
        notebook.AddPage(self._objects_tab, "Objects")

        self._scripts_tab = ScriptsTab(notebook, script_repository, repository, task_manager)
        notebook.AddPage(self._scripts_tab, "Scripts")

        self._server_tab = ServerTab(notebook, repository, task_manager)
        notebook.AddPage(self._server_tab, "Server")

        self._actions_tab = ActionsTab(notebook, repository, task_manager)
        notebook.AddPage(self._actions_tab, "Actions")

        outer.Add(notebook, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.SetSizer(outer)

        self._back_btn.Bind(wx.EVT_BUTTON, lambda evt: self._on_back())
        self._reload_btn.Bind(wx.EVT_BUTTON, self._on_reload)
        notebook.Bind(wx.EVT_NOTEBOOK_PAGE_CHANGED, self._on_tab_changed)
        self._task_manager.subscribe(lambda status, label: self._update_reload_button_state())

    def load_datasource(self, datasource: Datasource) -> None:
        # Requests queued for the previously shown datasource are moot now.
        self._task_manager.discard_queued()
        self._datasource = datasource
        self._scripts_loaded_for = None
        # Must happen here, synchronously on the UI thread - everything
        # below (listing objects, loading columns/indexes, running scripts,
        # export) runs on a background thread via TaskManager and can't
        # touch the shared sqlite3 connection itself (see warm_column_types).
        self._repository.warm_column_types(datasource)
        self._title_label.SetLabel(f"Data Explore — {datasource.name} ({datasource.type})")
        self._update_reload_button_state()
        self._server_tab.load_datasource(datasource)
        self._objects_tab.load_datasource(datasource)
        if self._notebook.GetCurrentPage() is self._server_tab:
            self._server_tab.on_activated()

    def _on_objects_loaded(self, datasource: Datasource, tables: List[str]) -> None:
        if datasource is not self._datasource:
            return
        if self._scripts_loaded_for is datasource:
            return  # a Reload - don't reset the script selection/editor
        self._scripts_loaded_for = datasource
        self._scripts_tab.load_datasource(datasource, tables)
        self._actions_tab.load_datasource(datasource)

    def _on_tab_changed(self, event: wx.BookCtrlEvent) -> None:
        event.Skip()
        # Page-change events of every nested notebook/Simplebook bubble up
        # to here too - only react to this notebook's own.
        if event.GetEventObject() is not self._notebook:
            return
        if self._notebook.GetCurrentPage() is self._server_tab:
            self._server_tab.on_activated()

    def on_system_schemas_changed(self) -> None:
        """Preferences > "Show system schemas" changed: refetch the tree."""
        if self._datasource is None:
            return
        self._cache.invalidate(self._datasource)
        # A selected object in a now-hidden system schema just disappears -
        # that's what the user asked for, not something to warn about.
        self._objects_tab.reload(report_missing=False)

    # ------------------------------------------------------------------
    # Reload - discards this datasource's cached objects/columns/indexes/
    # details/server views and re-fetches everything from scratch.
    # ------------------------------------------------------------------
    def _on_reload(self, event: wx.CommandEvent) -> None:
        if self._datasource is None:
            return
        datasource = self._datasource
        self._task_manager.discard_queued()
        self._cache.invalidate(datasource)
        self._details_cache.invalidate(datasource)
        self._server_tab.invalidate(datasource)
        self._repository.warm_column_types(datasource)  # see load_datasource
        # Unlike load_datasource, keep the user where they were: same
        # object and detail tab in Objects, same view in Server, and the
        # Scripts tab (local data only) untouched.
        self._objects_tab.reload()
        if self._notebook.GetCurrentPage() is self._server_tab:
            self._server_tab.on_activated()

    def _update_reload_button_state(self) -> None:
        self._reload_btn.Enable(self._datasource is not None and not self._task_manager.is_busy())

    # ------------------------------------------------------------------
    # Unsaved scripts (used by MainFrame's exit confirmation)
    # ------------------------------------------------------------------
    def list_unsaved_scripts(self) -> List[Script]:
        return self._scripts_tab.list_unsaved_scripts()

    def save_all_unsaved_scripts(self) -> None:
        self._scripts_tab.save_all_unsaved_scripts()

    def discard_all_unsaved_scripts(self) -> None:
        self._scripts_tab.discard_all_unsaved_scripts()

    def focus_script(self, script_id: int) -> None:
        self._notebook.SetSelection(self._notebook.FindPage(self._scripts_tab))
        self._scripts_tab.focus_script(script_id)
