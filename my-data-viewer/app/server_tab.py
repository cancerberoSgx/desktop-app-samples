"""The Data Explore page's "Server" tab: server/instance-level, read-only
lists - settings, roles and privileges, extensions/plugins, sessions,
locks, statistics, replication - as offered by the datasource's driver
(`SERVER_VIEWS` in app/catalog/<dialect>.py).

Each view is one `QueryResult`, shown in the same `QueryResultPanel` the
Data tab uses, so filtering (e.g. Settings LIKE "autovacuum"), sorting and
paging come for free (in Python, via `StaticQuerySource`). "Live" views
(sessions, locks, counters) can auto-refresh; a refresh keeps the user's
filters/sort/page (`QueryResultPanel.refresh_static`) and only runs while
this tab is actually on screen and no other task is running.
"""

import time
from typing import Any, Dict, List, Optional, Tuple

import wx

from .models import Datasource, QueryResult, ServerView
from .object_details_view import MessagePanel, describe_load_error
from .query_result_view import QueryResultPanel, StaticQuerySource
from .repositories import DatasourceRepository
from .task_manager import TaskManager

_INTERVALS = [("2 s", 2), ("5 s", 5), ("10 s", 10), ("30 s", 30), ("60 s", 60)]
_DEFAULT_INTERVAL_INDEX = 1


class ServerTab(wx.Panel):
    def __init__(self, parent: wx.Window, repository: DatasourceRepository, task_manager: TaskManager) -> None:
        super().__init__(parent)
        self._repository = repository
        self._task_manager = task_manager
        self._datasource: Optional[Datasource] = None
        self._views: List[ServerView] = []
        # Non-live views are fetched once per datasource until Reload.
        self._results: Dict[Tuple[Optional[int], str], QueryResult] = {}
        self._shown_key: Optional[str] = None  # view whose data the grid currently holds
        self._last_refresh = 0.0
        self._failed_key: Optional[str] = None  # auto-refresh doesn't retry a view that just failed

        outer = wx.BoxSizer(wx.HORIZONTAL)

        left = wx.BoxSizer(wx.VERTICAL)
        left.Add(wx.StaticText(self, label="Server"), 0, wx.BOTTOM, 4)
        self._list = wx.ListBox(self, choices=[], size=(220, -1))
        left.Add(self._list, 1, wx.EXPAND)
        outer.Add(left, 0, wx.EXPAND | wx.ALL, 12)

        right = wx.BoxSizer(wx.VERTICAL)
        self._title = wx.StaticText(self, label="")
        font = self._title.GetFont()
        font.MakeBold()
        self._title.SetFont(font)
        right.Add(self._title, 0, wx.BOTTOM, 2)
        self._description = wx.StaticText(self, label="")
        self._description.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
        right.Add(self._description, 0, wx.BOTTOM, 6)

        toolbar = wx.BoxSizer(wx.HORIZONTAL)
        self._refresh_btn = wx.Button(self, label="Refresh")
        toolbar.Add(self._refresh_btn, 0, wx.RIGHT, 12)
        self._auto_check = wx.CheckBox(self, label="Auto-refresh every")
        toolbar.Add(self._auto_check, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self._interval_choice = wx.Choice(self, choices=[label for label, _ in _INTERVALS])
        self._interval_choice.SetSelection(_DEFAULT_INTERVAL_INDEX)
        toolbar.Add(self._interval_choice, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        self._updated_label = wx.StaticText(self, label="")
        self._updated_label.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
        toolbar.Add(self._updated_label, 0, wx.ALIGN_CENTER_VERTICAL)
        right.Add(toolbar, 0, wx.EXPAND | wx.BOTTOM, 4)

        self._book = wx.Simplebook(self)
        self._result_panel = QueryResultPanel(self._book)
        self._message = MessagePanel(self._book)
        self._book.AddPage(self._result_panel, "result")
        self._book.AddPage(self._message, "message")
        right.Add(self._book, 1, wx.EXPAND)
        outer.Add(right, 1, wx.EXPAND | wx.TOP | wx.RIGHT | wx.BOTTOM, 12)
        self.SetSizer(outer)

        self._timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_timer, self._timer)
        self._timer.Start(1000)  # ticks every second; the chosen interval is checked in _on_timer

        self._list.Bind(wx.EVT_LISTBOX, lambda evt: self._load_selected(force=False))
        self._refresh_btn.Bind(wx.EVT_BUTTON, lambda evt: self._load_selected(force=True))
        self._auto_check.Bind(wx.EVT_CHECKBOX, lambda evt: self._update_controls())
        self._task_manager.subscribe(lambda status, label: self._update_controls())
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)
        self._update_controls()

    # ------------------------------------------------------------------
    def load_datasource(self, datasource: Datasource) -> None:
        """Lists the views; nothing is queried until the tab is shown
        (`on_activated`)."""
        self._datasource = datasource
        self._views = self._repository.server_views(datasource)
        self._list.Set([v.title for v in self._views])
        self._shown_key = None
        self._result_panel.clear()
        if self._views:
            self._list.SetSelection(0)
            self._show_header(self._views[0])
        self._message.set_message("")
        self._book.SetSelection(1)
        self._update_controls()

    def invalidate(self, datasource: Datasource) -> None:
        for key in [k for k in self._results if k[0] == datasource.id]:
            del self._results[key]
        self._shown_key = None

    def on_activated(self) -> None:
        """The tab became visible: load the selected view if the grid
        isn't already showing it."""
        view = self._selected_view()
        if view is not None and self._shown_key != view.key:
            self._load_selected(force=False)

    def clear(self) -> None:
        self._datasource = None
        self._views = []
        self._list.Set([])
        self._shown_key = None
        self._result_panel.clear()
        self._title.SetLabel("")
        self._description.SetLabel("")
        self._updated_label.SetLabel("")
        self._update_controls()

    # ------------------------------------------------------------------
    def _selected_view(self) -> Optional[ServerView]:
        index = self._list.GetSelection()
        if index == wx.NOT_FOUND or index >= len(self._views):
            return None
        return self._views[index]

    def _show_header(self, view: ServerView) -> None:
        self._title.SetLabel(view.title)
        self._description.SetLabel(view.description)
        self.Layout()

    def _load_selected(self, force: bool, auto: bool = False) -> None:
        view = self._selected_view()
        datasource = self._datasource
        if view is None or datasource is None:
            return
        self._show_header(view)
        self._update_controls()
        cache_key = (datasource.id, view.key)
        if not force and not view.live and cache_key in self._results:
            self._show_result(view, self._results[cache_key], refresh=False)
            return
        if not auto:
            self._message.set_message("Loading…")
            self._book.SetSelection(1)

        def is_current() -> bool:
            current = self._selected_view()
            return bool(self) and self._datasource is datasource and current is not None and current.key == view.key

        def on_success(result: QueryResult) -> None:
            self._failed_key = None
            if not view.live:
                self._results[cache_key] = result
            if is_current():
                self._show_result(view, result, refresh=auto)

        def on_error(exc: Exception) -> None:
            self._failed_key = view.key
            if is_current():
                self._shown_key = view.key
                self._message.set_message(describe_load_error(exc), is_error=True)
                self._book.SetSelection(1)
                self._updated_label.SetLabel("")

        def on_cancelled() -> None:
            if is_current() and not auto:
                self._message.set_message("Cancelled.")

        start_kwargs: Dict[str, Any] = dict(
            label=f"Loading server view: {datasource.name} - {view.title}",
            work=lambda: self._repository.get_server_view(datasource, view.key),
            on_success=on_success,
            on_error=on_error,
            on_cancelled=on_cancelled,
        )
        self._last_refresh = time.monotonic()
        if auto:
            self._task_manager.start(**start_kwargs)  # skipped silently if something else is running
        else:
            self._task_manager.run_when_idle("server-view", **start_kwargs)

    def _show_result(self, view: ServerView, result: QueryResult, refresh: bool) -> None:
        if refresh and self._shown_key == view.key and self._book.GetSelection() == 0:
            self._result_panel.refresh_static(result)
        else:
            self._result_panel.load(result.columns, StaticQuerySource(result))
        self._shown_key = view.key
        self._book.SetSelection(0)
        stamp = time.strftime("%H:%M:%S")
        self._updated_label.SetLabel(f"{len(result.rows):,} row(s) - updated {stamp}")
        self.Layout()

    # ------------------------------------------------------------------
    def _interval(self) -> int:
        index = self._interval_choice.GetSelection()
        return _INTERVALS[index if index != wx.NOT_FOUND else _DEFAULT_INTERVAL_INDEX][1]

    def _on_timer(self, event: wx.TimerEvent) -> None:
        view = self._selected_view()
        if (
            view is None
            or not view.live
            or not self._auto_check.GetValue()
            or self._datasource is None
            or self._task_manager.is_busy()
            or self._failed_key == view.key
            or not self.IsShownOnScreen()
            or time.monotonic() - self._last_refresh < self._interval()
        ):
            return
        self._load_selected(force=True, auto=True)

    def _update_controls(self) -> None:
        if not self:
            return
        view = self._selected_view()
        live = view is not None and view.live
        self._refresh_btn.Enable(view is not None and self._datasource is not None)
        self._auto_check.Enable(live)
        self._interval_choice.Enable(live)
        if not live and self._auto_check.GetValue():
            self._auto_check.SetToolTip("Auto-refresh applies to live views (sessions, locks, statistics…)")
        else:
            self._auto_check.UnsetToolTip()

    def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
        if event.GetEventObject() is self:
            self._timer.Stop()
        event.Skip()
