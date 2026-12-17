import time
from typing import Callable, List, Optional

import wx

from . import git_service
from .async_task import AsyncTaskRunner
from .branch_table import (
    SORT_AUTHOR,
    SORT_CREATED,
    SORT_NAME,
    SORT_SUBJECT,
    SORT_UPDATED,
    filter_branches,
    sort_branches,
)
from .formatting import format_timestamp
from .models import Branch, Project
from .repositories import SettingsRepository

# (label, days)
AGE_FILTERS = [
    ("Any time", None),
    ("Last 7 days", 7),
    ("Last 30 days", 30),
    ("Last 90 days", 90),
    ("Last year", 365),
]

COLUMNS = {
    SORT_NAME: ("Name", 260),
    SORT_CREATED: ("Created", 140),
    SORT_UPDATED: ("Updated", 140),
    SORT_SUBJECT: ("Last commit", 340),
    SORT_AUTHOR: ("Author", 150),
}

# Columns that are more useful newest-first on the first click.
_DESCENDING_FIRST = (SORT_CREATED, SORT_UPDATED)


class BranchListCtrl(wx.ListCtrl):
    """Virtual list (rows are formatted on demand), so repositories with
    thousands of branches stay responsive."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent, style=wx.LC_REPORT | wx.LC_VIRTUAL | wx.LC_SINGLE_SEL | wx.BORDER_SUNKEN)
        self.branches: List[Branch] = []
        self._relative_dates = True
        self._now = time.time()
        for column, (label, width) in COLUMNS.items():
            self.InsertColumn(column, label, width=width)
        self._current_attr = wx.ItemAttr()
        self._current_attr.SetFont(self.GetFont().Bold())

    def set_branches(self, branches: List[Branch], relative_dates: bool, now: float) -> None:
        self.branches = branches
        self._relative_dates = relative_dates
        self._now = now
        self.SetItemCount(len(branches))
        self.Refresh()

    def OnGetItemText(self, row: int, column: int) -> str:
        branch = self.branches[row]
        if column == SORT_NAME:
            return branch.name
        if column == SORT_CREATED:
            if branch.created_at is None:
                return "—"
            text = format_timestamp(branch.created_at, self._relative_dates, self._now)
            return text if branch.created_is_exact else f"~ {text}"
        if column == SORT_UPDATED:
            return format_timestamp(branch.updated_at, self._relative_dates, self._now)
        if column == SORT_SUBJECT:
            return f"{branch.commit}  {branch.subject}"
        return branch.author

    def OnGetItemAttr(self, row: int) -> Optional[wx.ItemAttr]:
        return self._current_attr if self.branches[row].is_current else None


class BranchesView(wx.Panel):
    """Git view: the project's local branches, with filters and sorting."""

    TITLE = "Branches"

    def __init__(
        self,
        parent: wx.Window,
        settings_repository: SettingsRepository,
        on_open_branch: Callable[[Project, Branch], None],
    ) -> None:
        super().__init__(parent)
        self._settings = settings_repository
        self._on_open_branch = on_open_branch
        self._project: Optional[Project] = None
        self._branches: List[Branch] = []
        self._load_id = 0
        self._sort_column = SORT_UPDATED
        self._sort_ascending = False

        toolbar = wx.BoxSizer(wx.HORIZONTAL)
        self._name_filter = wx.SearchCtrl(self, size=(220, -1))
        self._name_filter.ShowCancelButton(True)
        self._name_filter.SetDescriptiveText("Branch name")
        self._created_filter = self._make_age_filter()
        self._updated_filter = self._make_age_filter()
        self._count = wx.StaticText(self)
        toolbar.Add(self._name_filter, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 16)
        toolbar.Add(wx.StaticText(self, label="Created:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        toolbar.Add(self._created_filter, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 16)
        toolbar.Add(wx.StaticText(self, label="Updated:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        toolbar.Add(self._updated_filter, 0, wx.ALIGN_CENTER_VERTICAL)
        toolbar.AddStretchSpacer()
        toolbar.Add(self._count, 0, wx.ALIGN_CENTER_VERTICAL)

        self._list = BranchListCtrl(self)
        self._list.ShowSortIndicator(self._sort_column, self._sort_ascending)

        hint = wx.StaticText(
            self,
            label="Created comes from the local reflog: ~ means at least that old, — means not recorded.",
        )
        hint.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))

        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(toolbar, 0, wx.EXPAND | wx.ALL, 12)
        outer.Add(self._list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 12)
        outer.Add(hint, 0, wx.ALL, 12)
        self.SetSizer(outer)

        self._name_filter.Bind(wx.EVT_TEXT, lambda event: self.refresh_table())
        self._name_filter.Bind(wx.EVT_SEARCHCTRL_CANCEL_BTN, lambda event: self._name_filter.SetValue(""))
        self._created_filter.Bind(wx.EVT_CHOICE, lambda event: self.refresh_table())
        self._updated_filter.Bind(wx.EVT_CHOICE, lambda event: self.refresh_table())
        self._list.Bind(wx.EVT_LIST_COL_CLICK, self._on_column_click)
        # Double click or Enter.
        self._list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self._on_activated)

    def _make_age_filter(self) -> wx.Choice:
        choice = wx.Choice(self, choices=[label for label, _days in AGE_FILTERS])
        choice.SetSelection(0)
        return choice

    def set_project(self, project: Project) -> None:
        """Show another project, starting from clean filters."""
        self._project = project
        self._branches = []
        self._name_filter.ChangeValue("")
        self._created_filter.SetSelection(0)
        self._updated_filter.SetSelection(0)
        self.refresh_table()
        self.reload()

    def reload(self) -> None:
        """Re-read the branches from git."""
        if self._project is None:
            return
        path = self._project.path
        # A fresh runner per load: a shared one ignores run() while busy,
        # which would drop the load for a project opened while the previous
        # one is still loading. Outdated results are discarded by load_id.
        self._load_id += 1
        load_id = self._load_id
        self._set_count("Loading...")

        def on_success(branches: List[Branch]) -> None:
            if load_id == self._load_id:
                self._branches = branches
                self.refresh_table()

        def on_error(exc: Exception) -> None:
            if load_id == self._load_id:
                self._branches = []
                self.refresh_table()
                self._set_count("Could not read branches")
                wx.MessageBox(f"Could not read branches:\n\n{exc}", "Git error", wx.OK | wx.ICON_ERROR, self)

        AsyncTaskRunner(self).run(
            work=lambda: git_service.list_branches(path), on_success=on_success, on_error=on_error
        )

    def refresh_table(self) -> None:
        """Re-apply filters, sorting and date format to the loaded branches."""
        selected = self._list.GetFirstSelected()
        selected_name = self._list.branches[selected].name if selected != -1 else None

        now = time.time()
        visible = filter_branches(
            self._branches,
            now,
            name_contains=self._name_filter.GetValue(),
            created_within_days=AGE_FILTERS[self._created_filter.GetSelection()][1],
            updated_within_days=AGE_FILTERS[self._updated_filter.GetSelection()][1],
        )
        visible = sort_branches(visible, self._sort_column, self._sort_ascending)

        if selected != -1:
            self._list.Select(selected, on=False)
        self._list.set_branches(visible, self._settings.get_relative_dates(), now)
        for row, branch in enumerate(visible):
            if branch.name == selected_name:
                self._list.Select(row)
                self._list.EnsureVisible(row)
                break

        total = len(self._branches)
        noun = "branch" if total == 1 else "branches"
        self._set_count(f"{total} {noun}" if len(visible) == total else f"{len(visible)} of {total} {noun}")

    def _set_count(self, text: str) -> None:
        self._count.SetLabel(text)
        self.Layout()

    def _on_activated(self, event: wx.ListEvent) -> None:
        if self._project is not None:
            self._on_open_branch(self._project, self._list.branches[event.GetIndex()])

    def _on_column_click(self, event: wx.ListEvent) -> None:
        column = event.GetColumn()
        if column not in COLUMNS:
            return
        if column == self._sort_column:
            self._sort_ascending = not self._sort_ascending
        else:
            self._sort_column = column
            self._sort_ascending = column not in _DESCENDING_FIRST
        self._list.ShowSortIndicator(self._sort_column, self._sort_ascending)
        self.refresh_table()
