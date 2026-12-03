from typing import Optional

import wx
import wx.stc as stc

from .models import Datasource, IndexDetails
from .repositories import DatasourceRepository
from .sql_editor import SqlEditor
from .task_manager import TaskManager


class IndexDetailsDialog(wx.Dialog):
    """Read-only details of one index: its properties, its column list and
    its CREATE statement (copyable). Opened from the Indexes tab
    (double-click / Enter / right-click > "View Index Details…").

    The details are fetched when the dialog opens, through the app-wide
    TaskManager like every other datasource call, so the Indexes list
    itself stays as cheap to load as before. Callers must check
    `task_manager.is_busy()` before opening it, since `start()` refuses
    to run while another task is in flight."""

    def __init__(
        self,
        parent: wx.Window,
        repository: DatasourceRepository,
        task_manager: TaskManager,
        datasource: Datasource,
        table: str,
        index: str,
        schema: Optional[str] = None,
    ) -> None:
        super().__init__(
            parent,
            title=f"Index Details - {index}",
            size=(900, 780),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.MAXIMIZE_BOX,
        )
        self._details: Optional[IndexDetails] = None
        self._closed = False

        sizer = wx.BoxSizer(wx.VERTICAL)

        self._status_label = wx.StaticText(self, label=f"Loading details of index \"{index}\" on \"{table}\"…")
        sizer.Add(self._status_label, 0, wx.ALL, 8)

        splitter = wx.SplitterWindow(self, style=wx.SP_LIVE_UPDATE | wx.SP_3DSASH)
        top = wx.Panel(splitter)
        top_sizer = wx.BoxSizer(wx.VERTICAL)

        top_sizer.Add(wx.StaticText(top, label="Properties"), 0, wx.BOTTOM, 4)
        self._properties = wx.ListCtrl(top, style=wx.LC_REPORT | wx.BORDER_SUNKEN | wx.LC_SINGLE_SEL)
        self._properties.InsertColumn(0, "Property", width=220)
        self._properties.InsertColumn(1, "Value", width=560)
        top_sizer.Add(self._properties, 3, wx.EXPAND | wx.BOTTOM, 8)

        top_sizer.Add(wx.StaticText(top, label="Columns"), 0, wx.BOTTOM, 4)
        self._columns = wx.ListCtrl(top, style=wx.LC_REPORT | wx.BORDER_SUNKEN | wx.LC_SINGLE_SEL)
        for i, (label, width) in enumerate(
            [("#", 40), ("Column / expression", 300), ("Order", 60), ("Nulls", 100),
             ("Collation", 100), ("Operator class", 140), ("Included", 70)]
        ):
            self._columns.InsertColumn(i, label, width=width)
        top_sizer.Add(self._columns, 1, wx.EXPAND)
        top.SetSizer(top_sizer)

        bottom = wx.Panel(splitter)
        bottom_sizer = wx.BoxSizer(wx.VERTICAL)
        bottom_sizer.Add(wx.StaticText(bottom, label="CREATE statement"), 0, wx.TOP | wx.BOTTOM, 4)
        self._sql = SqlEditor(bottom)
        self._sql.SetWrapMode(stc.STC_WRAP_WORD)  # long index definitions stay readable
        self._sql.SetReadOnly(True)
        bottom_sizer.Add(self._sql, 1, wx.EXPAND)
        bottom.SetSizer(bottom_sizer)

        splitter.SetMinimumPaneSize(120)
        splitter.SplitHorizontally(top, bottom)
        splitter.SetSashGravity(0.5)
        # The splitter only has its real size once the dialog is laid out -
        # a position given to SplitHorizontally() up front gets clamped.
        wx.CallAfter(lambda: splitter and splitter.SetSashPosition(int(splitter.GetSize().height * 0.55)))
        sizer.Add(splitter, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)

        btn_sizer = wx.BoxSizer(wx.HORIZONTAL)
        btn_sizer.AddStretchSpacer()
        self._copy_btn = wx.Button(self, label="Copy SQL")
        self._copy_btn.Enable(False)
        close_btn = wx.Button(self, id=wx.ID_CLOSE, label="Close")
        btn_sizer.Add(self._copy_btn, 0, wx.RIGHT, 8)
        btn_sizer.Add(close_btn, 0)
        sizer.Add(btn_sizer, 0, wx.EXPAND | wx.ALL, 8)

        self.SetSizer(sizer)
        self.SetEscapeId(wx.ID_CLOSE)
        self._copy_btn.Bind(wx.EVT_BUTTON, self._on_copy)
        close_btn.Bind(wx.EVT_BUTTON, lambda evt: self.EndModal(wx.ID_CLOSE))
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)

        task_manager.start(
            label=f"Loading index details: {datasource.name}.{table}.{index}",
            work=lambda: repository.get_index_details(datasource, table, index, schema),
            on_success=self._show_details,
            on_error=self._show_error,
        )

    def _show_details(self, details: IndexDetails) -> None:
        if self._closed or not self:
            return
        self._details = details
        self._status_label.SetLabel(f"Index \"{details.name}\" on table \"{details.table}\"")

        for row, (label, value) in enumerate(details.properties):
            self._properties.InsertItem(row, label)
            self._properties.SetItem(row, 1, value)

        for row, col in enumerate(details.columns):
            self._columns.InsertItem(row, str(col.position))
            self._columns.SetItem(row, 1, col.expression)
            self._columns.SetItem(row, 2, col.sort)
            self._columns.SetItem(row, 3, col.nulls)
            self._columns.SetItem(row, 4, col.collation)
            self._columns.SetItem(row, 5, col.opclass)
            self._columns.SetItem(row, 6, "Yes" if col.included else "")

        self._sql.SetReadOnly(False)
        self._sql.SetText(details.create_sql)
        self._sql.SetReadOnly(True)
        self._sql.EmptyUndoBuffer()
        self._copy_btn.Enable(True)

    def _show_error(self, exc: Exception) -> None:
        if self._closed or not self:
            return
        self._status_label.SetLabel("Could not load index details.")
        wx.MessageBox(f"Could not load index details:\n\n{exc}", "Index Details", wx.OK | wx.ICON_ERROR, self)

    def _on_copy(self, event: wx.CommandEvent) -> None:
        if self._details is None:
            return
        if wx.TheClipboard.Open():
            wx.TheClipboard.SetData(wx.TextDataObject(self._details.create_sql))
            wx.TheClipboard.Close()
            self._status_label.SetLabel(
                f"Index \"{self._details.name}\" on table \"{self._details.table}\" - CREATE statement copied"
            )

    def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
        if event.GetEventObject() is self:
            self._closed = True
        event.Skip()
