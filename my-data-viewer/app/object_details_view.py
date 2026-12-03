"""Generic rendering of `ObjectDetails` (see app/models.py): a "Properties"
tab, one tab per `DetailSection` and a "DDL" tab. Used by the Objects tree
both inside a table's Fields/Data/Indexes notebook (`DetailPages`, appended
after those three) and on its own for functions, sequences, types, triggers
and events (`ObjectInfoPanel`).

Nothing here knows about a particular database: the tab titles come from
the driver's DETAIL_TABS and the content from its catalog module, so a new
dialect or object kind needs no UI change.
"""

from typing import Callable, Dict, List, Optional, Tuple

import wx
import wx.stc as stc

from .catalog.common import PermissionDeniedError, fmt
from .models import KIND_SINGULAR, Datasource, DbObject, DetailSection, ObjectDetails
from .repositories import DatasourceRepository
from .sql_editor import SqlEditor
from .task_manager import TaskManager

PROPERTIES_TITLE = "Properties"
DDL_TITLE = "DDL"

_MAX_COLUMN_WIDTH = 420


def describe_load_error(exc: Exception) -> str:
    """Text shown in place of content that couldn't be loaded. Permission
    problems get their own wording - they are expected on accounts with
    limited rights, not a malfunction."""
    if isinstance(exc, PermissionDeniedError):
        return (
            "Permission denied\n\n"
            "The database user of this datasource is not allowed to read this information.\n\n"
            f"Server message: {exc}"
        )
    return f"Could not load this information:\n\n{exc}"


def copy_to_clipboard(text: str) -> None:
    if wx.TheClipboard.Open():
        wx.TheClipboard.SetData(wx.TextDataObject(text))
        wx.TheClipboard.Close()


class MessagePanel(wx.Panel):
    """A wrapped, centred message - "Loading…", "Permission denied …",
    "No triggers", or a hint about what a tree folder contains."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent)
        self._text = wx.StaticText(self, label="", style=wx.ST_NO_AUTORESIZE)
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self._text, 1, wx.EXPAND | wx.ALL, 16)
        self.SetSizer(sizer)
        self._message = ""
        self.Bind(wx.EVT_SIZE, self._on_size)

    def set_message(self, message: str, is_error: bool = False) -> None:
        self._message = message
        if is_error:
            dark = wx.SystemSettings.GetAppearance().IsDark()
            colour = wx.Colour(240, 110, 110) if dark else wx.Colour(170, 30, 30)
        else:
            colour = wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT)
        self._text.SetForegroundColour(colour)
        self._rewrap()

    def _on_size(self, event: wx.SizeEvent) -> None:
        event.Skip()
        wx.CallAfter(self._rewrap)

    def _rewrap(self) -> None:
        if not self:
            return
        self._text.SetLabel(self._message)
        width = self.GetClientSize().width - 32
        if width > 50:
            self._text.Wrap(width)
        self.Layout()


class _SwitchablePage(wx.Panel):
    """A notebook page that shows either its content or a message."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent)
        self._book = wx.Simplebook(self)
        self._message = MessagePanel(self._book)
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self._book, 1, wx.EXPAND)
        self.SetSizer(sizer)

    def _set_content(self, content: wx.Window) -> None:
        self._book.AddPage(content, "content")
        self._book.AddPage(self._message, "message")

    def show_message(self, message: str, is_error: bool = False) -> None:
        self._message.set_message(message, is_error)
        self._book.SetSelection(1)

    def show_content(self) -> None:
        self._book.SetSelection(0)


def _fill_list(list_ctrl: wx.ListCtrl, columns: List[str], rows: List[tuple]) -> None:
    list_ctrl.ClearAll()
    for i, name in enumerate(columns):
        list_ctrl.InsertColumn(i, name)
    for r, row in enumerate(rows):
        list_ctrl.InsertItem(r, _cell(row[0]) if row else "")
        for c in range(1, len(columns)):
            list_ctrl.SetItem(r, c, _cell(row[c]))
    for i, name in enumerate(columns):
        longest = max([len(name)] + [len(_cell(row[i])) for row in rows[:200]])
        list_ctrl.SetColumnWidth(i, max(60, min(_MAX_COLUMN_WIDTH, 8 * longest + 24)))


def _cell(value) -> str:
    """One line, bounded - a ListCtrl cell measures the whole string (see
    the large-values note in CLAUDE.md); the row viewer shows it all."""
    text = fmt(value).replace("\r", " ").replace("\n", " ")
    return text if len(text) <= 300 else text[:300] + "…"


class RowViewerDialog(wx.Dialog):
    """Every column of one row, untruncated - for long definitions,
    queries and check clauses that a list cell can only show in part."""

    def __init__(self, parent: wx.Window, title: str, columns: List[str], row: tuple) -> None:
        super().__init__(parent, title=title, size=wx.Size(760, 520), style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
        text = "\n\n".join(f"{name}:\n{fmt(value)}" for name, value in zip(columns, row))
        ctrl = wx.TextCtrl(self, value=text, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP | wx.HSCROLL)
        ctrl.SetFont(wx.Font(wx.FontInfo(10).Family(wx.FONTFAMILY_TELETYPE)))
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(ctrl, 1, wx.EXPAND | wx.ALL, 8)
        buttons = wx.BoxSizer(wx.HORIZONTAL)
        buttons.AddStretchSpacer()
        copy_btn = wx.Button(self, label="Copy")
        close_btn = wx.Button(self, id=wx.ID_CLOSE, label="Close")
        buttons.Add(copy_btn, 0, wx.RIGHT, 8)
        buttons.Add(close_btn, 0)
        sizer.Add(buttons, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        self.SetSizer(sizer)
        self.SetEscapeId(wx.ID_CLOSE)
        copy_btn.Bind(wx.EVT_BUTTON, lambda evt: copy_to_clipboard(text))
        close_btn.Bind(wx.EVT_BUTTON, lambda evt: self.EndModal(wx.ID_CLOSE))


class TablePage(_SwitchablePage):
    """A list of rows (the Properties tab, or one DetailSection).
    Double-click / Enter opens the row in full; right-click copies."""

    def __init__(self, parent: wx.Window, title: str) -> None:
        super().__init__(parent)
        self._title = title
        self._columns: List[str] = []
        self._rows: List[tuple] = []
        self._list = wx.ListCtrl(self._book, style=wx.LC_REPORT | wx.BORDER_SUNKEN | wx.LC_SINGLE_SEL)
        self._set_content(self._list)
        self._list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, lambda evt: self._open_row(evt.GetIndex()))
        self._list.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self._on_right_click)

    def show_rows(self, columns: List[str], rows: List[tuple], empty_message: str) -> None:
        self._columns, self._rows = list(columns), list(rows)
        if not rows:
            self.show_message(empty_message)
            return
        _fill_list(self._list, self._columns, self._rows)
        self.show_content()

    def _open_row(self, index: int) -> None:
        if 0 <= index < len(self._rows):
            with RowViewerDialog(self, f"{self._title} - row {index + 1}", self._columns, self._rows[index]) as dlg:
                dlg.ShowModal()

    def _on_right_click(self, event: wx.ListEvent) -> None:
        index = event.GetIndex()
        if not 0 <= index < len(self._rows):
            return
        row = self._rows[index]
        menu = wx.Menu()
        view_item = menu.Append(wx.ID_ANY, "View Row…")
        first_item = menu.Append(wx.ID_ANY, f"Copy {self._columns[0]}")
        last_item = menu.Append(wx.ID_ANY, f"Copy {self._columns[-1]}") if len(self._columns) > 1 else None
        row_item = menu.Append(wx.ID_ANY, "Copy Row (tab-separated)")
        menu.Bind(wx.EVT_MENU, lambda evt: self._open_row(index), view_item)
        menu.Bind(wx.EVT_MENU, lambda evt: copy_to_clipboard(fmt(row[0])), first_item)
        if last_item is not None:
            menu.Bind(wx.EVT_MENU, lambda evt: copy_to_clipboard(fmt(row[-1])), last_item)
        menu.Bind(wx.EVT_MENU, lambda evt: copy_to_clipboard("\t".join(fmt(v) for v in row)), row_item)
        self._list.PopupMenu(menu)
        menu.Destroy()


class DdlPage(_SwitchablePage):
    """Read-only, syntax-highlighted DDL with a Copy button."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent)
        content = wx.Panel(self._book)
        sizer = wx.BoxSizer(wx.VERTICAL)
        self._editor = SqlEditor(content)
        self._editor.SetWrapMode(stc.STC_WRAP_WORD)
        self._editor.SetReadOnly(True)
        sizer.Add(self._editor, 1, wx.EXPAND)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.AddStretchSpacer()
        copy_btn = wx.Button(content, label="Copy SQL")
        row.Add(copy_btn, 0, wx.TOP, 6)
        sizer.Add(row, 0, wx.EXPAND)
        content.SetSizer(sizer)
        self._set_content(content)
        copy_btn.Bind(wx.EVT_BUTTON, lambda evt: copy_to_clipboard(self._editor.GetText()))

    def show_ddl(self, ddl: str) -> None:
        if not ddl.strip():
            self.show_message("This datasource does not provide a definition for this object.")
            return
        self._editor.SetReadOnly(False)
        self._editor.SetText(ddl)
        self._editor.SetReadOnly(True)
        self._editor.EmptyUndoBuffer()
        self.show_content()


class DetailPages:
    """Properties / <sections…> / DDL pages appended to a notebook owned by
    someone else, from page `first_index` on. `set_tabs` rebuilds them
    only when the set of titles changes, so switching between two tables
    keeps the user on the same tab."""

    def __init__(self, notebook: wx.Notebook, first_index: int) -> None:
        self._notebook = notebook
        self._first = first_index
        self._titles: Optional[List[str]] = None
        self._properties: Optional[TablePage] = None
        self._sections: Dict[str, TablePage] = {}
        self._ddl: Optional[DdlPage] = None

    def set_tabs(self, section_titles: List[str]) -> None:
        titles = [PROPERTIES_TITLE] + list(section_titles) + [DDL_TITLE]
        if titles == self._titles:
            return
        selected = self._notebook.GetSelection()
        selected_title = self._notebook.GetPageText(selected) if selected != wx.NOT_FOUND else None
        while self._notebook.GetPageCount() > self._first:
            self._notebook.DeletePage(self._first)
        self._titles = titles
        self._properties = TablePage(self._notebook, PROPERTIES_TITLE)
        self._notebook.AddPage(self._properties, PROPERTIES_TITLE)
        self._sections = {}
        for title in section_titles:
            page = TablePage(self._notebook, title)
            self._sections[title] = page
            self._notebook.AddPage(page, title)
        self._ddl = DdlPage(self._notebook)
        self._notebook.AddPage(self._ddl, DDL_TITLE)
        if selected_title in titles:
            self._notebook.SetSelection(self._first + titles.index(selected_title))
        elif selected != wx.NOT_FOUND and selected < self._first:
            self._notebook.SetSelection(selected)
        else:
            self._notebook.SetSelection(0)

    def owns(self, page_index: int) -> bool:
        return self._titles is not None and page_index >= self._first

    def _pages(self) -> List[_SwitchablePage]:
        pages: List[_SwitchablePage] = []
        if self._properties is not None:
            pages.append(self._properties)
        pages += list(self._sections.values())
        if self._ddl is not None:
            pages.append(self._ddl)
        return pages

    def show_message(self, message: str, is_error: bool = False) -> None:
        for page in self._pages():
            page.show_message(message, is_error)

    def show(self, details: ObjectDetails) -> None:
        if self._properties is not None:
            self._properties.show_rows(["Property", "Value"], details.properties, "No properties.")
        by_title = {s.title: s for s in details.sections}
        for title, page in self._sections.items():
            section: Optional[DetailSection] = by_title.get(title)
            if section is None:
                page.show_message("Not available for this object.")
            elif section.error:
                is_permission = section.error.startswith("Permission denied")
                prefix = "" if is_permission else "Could not load this section:\n\n"
                page.show_message(prefix + section.error, is_error=True)
            else:
                page.show_rows(section.columns, section.rows, f"No {title.lower()}.")
        if self._ddl is not None:
            self._ddl.show_ddl(details.ddl)


class DetailsCache:
    """Fetched ObjectDetails per (datasource id, object), until Reload."""

    def __init__(self) -> None:
        self._details: Dict[Tuple[Optional[int], DbObject], ObjectDetails] = {}

    def get(self, datasource: Datasource, obj: DbObject) -> Optional[ObjectDetails]:
        return self._details.get((datasource.id, obj))

    def set(self, datasource: Datasource, obj: DbObject, details: ObjectDetails) -> None:
        self._details[(datasource.id, obj)] = details

    def invalidate(self, datasource: Datasource) -> None:
        for key in [k for k in self._details if k[0] == datasource.id]:
            del self._details[key]


def load_details(
    task_manager: TaskManager,
    repository: DatasourceRepository,
    cache: DetailsCache,
    datasource: Datasource,
    obj: DbObject,
    pages: DetailPages,
    is_current: Callable[[], bool],
    queue_key: str,
) -> None:
    """Show `obj`'s details in `pages`, from the cache or via a queued
    task. `is_current` guards against a result arriving after the user
    already moved on to another object."""
    cached = cache.get(datasource, obj)
    if cached is not None:
        pages.show(cached)
        return
    pages.show_message("Loading…")

    def on_success(details: ObjectDetails) -> None:
        cache.set(datasource, obj, details)
        if is_current():
            pages.show(details)

    def on_error(exc: Exception) -> None:
        if is_current():
            pages.show_message(describe_load_error(exc), is_error=True)

    def on_cancelled() -> None:
        if is_current():
            pages.show_message("Cancelled.")

    task_manager.run_when_idle(
        queue_key,
        label=f"Loading details: {datasource.name}.{obj.schema}.{obj.display}",
        work=lambda: repository.get_object_details(datasource, obj),
        on_success=on_success,
        on_error=on_error,
        on_cancelled=on_cancelled,
    )


class ObjectInfoPanel(wx.Panel):
    """Details of a non-relation object (function, procedure, sequence,
    type, trigger, event): a title plus Properties / sections / DDL."""

    def __init__(
        self, parent: wx.Window, repository: DatasourceRepository, task_manager: TaskManager, cache: DetailsCache
    ) -> None:
        super().__init__(parent)
        self._repository = repository
        self._task_manager = task_manager
        self._cache = cache
        self._datasource: Optional[Datasource] = None
        self._obj: Optional[DbObject] = None

        sizer = wx.BoxSizer(wx.VERTICAL)
        self._title = wx.StaticText(self, label="")
        font = self._title.GetFont()
        font.MakeBold()
        self._title.SetFont(font)
        sizer.Add(self._title, 0, wx.BOTTOM, 8)
        self._notebook = wx.Notebook(self)
        self._pages = DetailPages(self._notebook, 0)
        sizer.Add(self._notebook, 1, wx.EXPAND)
        self.SetSizer(sizer)

    def load(self, datasource: Datasource, obj: DbObject) -> None:
        self._datasource, self._obj = datasource, obj
        kind_label = KIND_SINGULAR.get(obj.kind, obj.kind)
        self._title.SetLabel(f"{kind_label}: {obj.schema}.{obj.display}")
        self._pages.set_tabs(self._repository.detail_tabs(datasource, obj.kind))
        load_details(
            self._task_manager,
            self._repository,
            self._cache,
            datasource,
            obj,
            self._pages,
            is_current=lambda: self._datasource is datasource and self._obj == obj,
            queue_key="object-details",
        )

    def clear(self) -> None:
        self._datasource = None
        self._obj = None
        self._title.SetLabel("")
