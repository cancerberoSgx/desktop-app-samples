import time
from typing import Callable, List, Optional, Tuple

import wx

from . import git_service
from .async_task import AsyncTaskRunner
from .formatting import format_changes, format_timestamp
from .models import Branch, Commit, CommitPage, FileChange, HistoryEvent, Project
from .repositories import SettingsRepository

PAGE_SIZE = 100
# Adding thousands of tree items at once would freeze the window.
TREE_BATCH_SIZE = 500

COL_COMMIT, COL_MESSAGE, COL_CHANGES, COL_DATE, COL_AUTHOR = range(5)
COMMIT_COLUMNS = [("Commit", 95), ("Message", 240), ("Changes", 150), ("Date", 115), ("Author", 130)]
COL_STATUS, COL_INSERTIONS, COL_DELETIONS, COL_FILE = range(4)
FILE_COLUMNS = [("Status", 80), ("+", 55), ("−", 55), ("File", 500)]


class _LatestLoad:
    """Runs loads where a newer one supersedes those still in flight, whose
    results are dropped."""

    def __init__(self, window: wx.Window) -> None:
        self._window = window
        self._id = 0

    def cancel(self) -> None:
        self._id += 1

    def run(self, work: Callable, on_success: Callable, on_error: Callable[[Exception], None]) -> None:
        self._id += 1
        load_id = self._id

        def if_latest(callback: Callable) -> Callable:
            return lambda result: callback(result) if load_id == self._id else None

        AsyncTaskRunner(self._window).run(work, if_latest(on_success), if_latest(on_error))


class HistoryTree(wx.TreeCtrl):
    """"All commits", with the branch's merges and rebases below it."""

    def __init__(self, parent: wx.Window, on_select: Callable[[Optional[HistoryEvent]], None]) -> None:
        super().__init__(parent, style=wx.TR_HAS_BUTTONS | wx.TR_LINES_AT_ROOT | wx.TR_SINGLE | wx.BORDER_SUNKEN)
        self._on_select = on_select
        self._relative_dates = True
        self._rebuilding = False
        self.Bind(wx.EVT_TREE_SEL_CHANGED, self._on_selection)
        self.Bind(wx.EVT_TREE_ITEM_EXPANDING, self._on_expanding)

    def set_events(self, events: List[HistoryEvent], relative_dates: bool) -> None:
        """Rebuild the tree with "All commits" selected, without calling
        on_select."""
        self._relative_dates = relative_dates
        self._rebuilding = True
        self.DeleteAllItems()
        root = self.AddRoot("All commits")
        self._append(root, events)
        self.Expand(root)
        self.SelectItem(root)
        self._rebuilding = False

    def set_relative_dates(self, relative_dates: bool) -> None:
        self._relative_dates = relative_dates
        if self.GetRootItem().IsOk():
            self._relabel(self.GetRootItem(), time.time())

    def _relabel(self, parent: wx.TreeItemId, now: float) -> None:
        item, cookie = self.GetFirstChild(parent)
        while item.IsOk():
            data = self.GetItemData(item)
            if isinstance(data, HistoryEvent):
                self.SetItemText(item, self._label(data, now))
                self._relabel(item, now)
            item, cookie = self.GetNextChild(parent, cookie)

    def _label(self, event: HistoryEvent, now: float) -> str:
        date = format_timestamp(event.timestamp, self._relative_dates, now)
        return f"{'↻ ' if event.is_rebase else ''}{event.title}  ·  {date}"

    def _append(self, parent: wx.TreeItemId, events: List[HistoryEvent]) -> Optional[wx.TreeItemId]:
        """Add the first batch of `events`, then an item that adds the rest.
        Returns the first item added."""
        first = None
        now = time.time()
        for event in events[:TREE_BATCH_SIZE]:
            item = self.AppendItem(parent, self._label(event, now), data=event)
            # The children themselves are added when it's expanded.
            self.SetItemHasChildren(item, bool(event.children))
            first = first or item
        rest = events[TREE_BATCH_SIZE:]
        if rest:
            self.AppendItem(parent, f"Show more ({len(rest):,} left)...", data=rest)
        return first

    def _on_expanding(self, event: wx.TreeEvent) -> None:
        item = event.GetItem()
        data = self.GetItemData(item)
        if isinstance(data, HistoryEvent) and not self.GetChildrenCount(item, recursively=False):
            self._append(item, data.children)

    def _on_selection(self, event: wx.TreeEvent) -> None:
        item = event.GetItem()
        if self._rebuilding or not item.IsOk():
            return
        data = self.GetItemData(item)
        if isinstance(data, list):
            # Not from inside the event: it deletes the item being selected.
            wx.CallAfter(self._show_more, item, data)
        else:
            self._on_select(data)

    def _show_more(self, item: wx.TreeItemId, rest: List[HistoryEvent]) -> None:
        # The tree may have been rebuilt, or the selection moved, meanwhile.
        if self.GetSelection() != item:
            return
        first = self._append(self.GetItemParent(item), rest)
        self.SelectItem(first)
        self.Delete(item)


class CommitListCtrl(wx.ListCtrl):
    """One page of commits."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent, style=wx.LC_REPORT | wx.LC_VIRTUAL | wx.LC_SINGLE_SEL | wx.BORDER_SUNKEN)
        self.commits: List[Commit] = []
        self._relative_dates = True
        self._now = time.time()
        for column, (label, width) in enumerate(COMMIT_COLUMNS):
            self.InsertColumn(column, label, width=width)
        self.Bind(wx.EVT_SIZE, self._on_size)

    def _on_size(self, event: wx.SizeEvent) -> None:
        """Give the message whatever width the other columns leave."""
        event.Skip()
        others = sum(self.GetColumnWidth(c) for c in range(len(COMMIT_COLUMNS)) if c != COL_MESSAGE)
        self.SetColumnWidth(COL_MESSAGE, max(COMMIT_COLUMNS[COL_MESSAGE][1], self.GetClientSize().width - others))

    def set_commits(self, commits: List[Commit], relative_dates: bool) -> None:
        selected = self.GetFirstSelected()
        if selected != -1:
            self.Select(selected, on=False)
        self.commits = commits
        self.set_relative_dates(relative_dates)
        self.SetItemCount(len(commits))
        if commits:
            self.EnsureVisible(0)
            self.Focus(0)
            self.Select(0)

    def set_relative_dates(self, relative_dates: bool) -> None:
        self._relative_dates = relative_dates
        self._now = time.time()
        self.Refresh()

    def OnGetItemText(self, row: int, column: int) -> str:
        commit = self.commits[row]
        if column == COL_COMMIT:
            return commit.short_hash
        if column == COL_MESSAGE:
            return commit.subject
        if column == COL_CHANGES:
            return format_changes(commit.files_changed, commit.insertions, commit.deletions)
        if column == COL_DATE:
            return format_timestamp(commit.committed_at, self._relative_dates, self._now)
        return commit.author


class FileListCtrl(wx.ListCtrl):
    """Files changed by the selected commit."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent, style=wx.LC_REPORT | wx.LC_VIRTUAL | wx.LC_SINGLE_SEL | wx.BORDER_SUNKEN)
        self._files: List[FileChange] = []
        for column, (label, width) in enumerate(FILE_COLUMNS):
            align = wx.LIST_FORMAT_RIGHT if column in (COL_INSERTIONS, COL_DELETIONS) else wx.LIST_FORMAT_LEFT
            self.InsertColumn(column, label, format=align, width=width)

    def set_files(self, files: List[FileChange]) -> None:
        self._files = files
        self.SetItemCount(len(files))
        self.Refresh()

    def OnGetItemText(self, row: int, column: int) -> str:
        file = self._files[row]
        if column == COL_STATUS:
            return file.status
        if column == COL_FILE:
            return f"{file.old_path} → {file.path}" if file.old_path else file.path
        count = file.insertions if column == COL_INSERTIONS else file.deletions
        return "binary" if count is None else str(count)


class BranchPage(wx.Panel):
    """One branch: its merges and rebases on the left, which filter the
    paginated commits on the right, with the selected commit's details."""

    def __init__(
        self,
        parent: wx.Window,
        settings_repository: SettingsRepository,
        on_projects: Callable[[], None],
        on_back: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._settings = settings_repository
        self._project: Optional[Project] = None
        self._branch: Optional[Branch] = None
        self._event: Optional[HistoryEvent] = None
        self._page = 0
        self._sashes_placed = False
        self._history_load = _LatestLoad(self)
        self._commits_load = _LatestLoad(self)
        self._files_load = _LatestLoad(self)
        gray = wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT)

        projects_btn = wx.Button(self, label="Projects", style=wx.BORDER_NONE | wx.BU_EXACTFIT)
        self._project_btn = wx.Button(self, style=wx.BORDER_NONE | wx.BU_EXACTFIT)
        branches_btn = wx.Button(self, label="Branches", style=wx.BORDER_NONE | wx.BU_EXACTFIT)
        self._name = wx.StaticText(self, style=wx.ST_ELLIPSIZE_END)
        font = self._name.GetFont()
        font.SetPointSize(font.GetPointSize() + 4)
        self._name.SetFont(font.Bold())
        refresh_btn = wx.Button(self, label="Refresh")
        header = wx.BoxSizer(wx.HORIZONTAL)
        for button in (projects_btn, self._project_btn, branches_btn):
            header.Add(button, 0, wx.ALIGN_CENTER_VERTICAL)
            header.Add(wx.StaticText(self, label="›"), 0, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 4)
        header.Add(self._name, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT | wx.RIGHT, 4)
        header.Add(refresh_btn, 0, wx.ALIGN_CENTER_VERTICAL)

        splitter = wx.SplitterWindow(self, style=wx.SP_LIVE_UPDATE)
        splitter.SetMinimumPaneSize(150)

        left = wx.Panel(splitter)
        self._tree = HistoryTree(left, self._on_event_selected)
        self._history_hint = wx.StaticText(left, style=wx.ST_ELLIPSIZE_END)
        self._history_hint.SetForegroundColour(gray)
        left_sizer = wx.BoxSizer(wx.VERTICAL)
        left_sizer.Add(self._tree, 1, wx.EXPAND)
        left_sizer.Add(self._history_hint, 0, wx.EXPAND | wx.TOP, 6)
        left.SetSizer(left_sizer)

        self._right = right = wx.SplitterWindow(splitter, style=wx.SP_LIVE_UPDATE)
        right.SetMinimumPaneSize(100)
        right.SetSashGravity(0.65)
        right.SplitHorizontally(self._build_commits(right), self._build_details(right))
        splitter.SplitVertically(left, right, 300)

        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(header, 0, wx.EXPAND | wx.ALL, 12)
        outer.Add(splitter, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.SetSizer(outer)

        projects_btn.Bind(wx.EVT_BUTTON, lambda event: on_projects())
        self._project_btn.Bind(wx.EVT_BUTTON, lambda event: on_back())
        branches_btn.Bind(wx.EVT_BUTTON, lambda event: on_back())
        refresh_btn.Bind(wx.EVT_BUTTON, lambda event: self.reload())

    def _build_commits(self, parent: wx.Window) -> wx.Window:
        panel = wx.Panel(parent)
        self._only_branch = wx.CheckBox(panel, label="Only this branch")
        self._range = wx.StaticText(panel)
        self._previous_btn = wx.Button(panel, label="← Newer")
        self._next_btn = wx.Button(panel, label="Older →")
        self._commits = CommitListCtrl(panel)

        toolbar = wx.BoxSizer(wx.HORIZONTAL)
        toolbar.Add(self._only_branch, 0, wx.ALIGN_CENTER_VERTICAL)
        toolbar.AddStretchSpacer()
        toolbar.Add(self._range, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        toolbar.Add(self._previous_btn, 0, wx.RIGHT, 4)
        toolbar.Add(self._next_btn)
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(toolbar, 0, wx.EXPAND | wx.LEFT | wx.BOTTOM, 6)
        sizer.Add(self._commits, 1, wx.EXPAND | wx.LEFT, 6)
        panel.SetSizer(sizer)

        self._only_branch.Bind(wx.EVT_CHECKBOX, lambda event: self._load_commits(0))
        self._previous_btn.Bind(wx.EVT_BUTTON, lambda event: self._load_commits(self._page - 1))
        self._next_btn.Bind(wx.EVT_BUTTON, lambda event: self._load_commits(self._page + 1))
        self._commits.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_commit_selected)
        return panel

    def _build_details(self, parent: wx.Window) -> wx.Window:
        self._details = details = wx.SplitterWindow(parent, style=wx.SP_LIVE_UPDATE)
        details.SetMinimumPaneSize(150)
        details.SetSashGravity(0.45)
        self._message = wx.TextCtrl(details, style=wx.TE_MULTILINE | wx.TE_READONLY)
        self._files = FileListCtrl(details)
        details.SplitVertically(self._message, self._files)
        return details

    def open_branch(self, project: Project, branch: Branch) -> None:
        self._project = project
        self._branch = branch
        self._project_btn.SetLabel(wx.Control.EscapeMnemonics(project.name))
        self._name.SetLabelText(branch.name)
        self._name.SetToolTip(branch.name)
        self._only_branch.SetValue(False)
        self._only_branch.Disable()  # Until the default branch is known.
        self.Layout()
        if not self._sashes_placed:
            # Only now do the splitters have their real size. Afterwards
            # they stay where the user leaves them.
            self._sashes_placed = True
            wx.CallAfter(self._place_sashes)
        self.reload()
        self._tree.SetFocus()

    def _place_sashes(self) -> None:
        self._right.SetSashPosition(int(self._right.GetClientSize().height * 0.6))
        self._details.SetSashPosition(int(self._details.GetClientSize().width * 0.5))

    def close(self) -> None:
        """Drop the loads in flight, so a late error doesn't pop up over
        another page."""
        for load in (self._history_load, self._commits_load, self._files_load):
            load.cancel()

    def reload(self) -> None:
        """Re-read everything from git, back to the first page of all commits."""
        if self._project is None or self._branch is None:
            return
        self._event = None
        self._load_history()
        self._load_commits(0)

    def apply_preferences(self) -> None:
        relative_dates = self._settings.get_relative_dates()
        self._commits.set_relative_dates(relative_dates)
        self._tree.set_relative_dates(relative_dates)

    def _load_history(self) -> None:
        path, branch = self._project.path, self._branch.name
        self._tree.set_events([], self._settings.get_relative_dates())
        self._set_hint("Loading...")

        def on_success(events: List[HistoryEvent]) -> None:
            self._tree.set_events(events, self._settings.get_relative_dates())
            self._set_hint(
                "↻ rebases come from the local reflog",
                "Git doesn't record rebases in the history. Only those made in this clone, "
                "and not yet expired from its reflog (90 days by default), are listed.\n"
                "Fast-forward merges leave no trace either.",
            )

        self._history_load.run(
            lambda: git_service.load_history(path, branch),
            on_success,
            lambda exc: self._set_hint("Could not read the history", str(exc)),
        )

    def _set_hint(self, text: str, tooltip: str = "") -> None:
        self._history_hint.SetLabel(text)
        self._history_hint.SetToolTip(tooltip)

    def _on_event_selected(self, event: Optional[HistoryEvent]) -> None:
        self._event = event
        self._load_commits(0)

    def _load_commits(self, page: int) -> None:
        path, branch = self._project.path, self._branch.name
        revisions: Tuple[str, ...] = self._event.revisions if self._event else (f"refs/heads/{branch}",)
        only_branch = self._only_branch.GetValue()
        self._page = page
        self._range.SetLabel("Loading...")
        self._previous_btn.Disable()
        self._next_btn.Disable()
        self._range.GetContainingSizer().Layout()

        def on_error(exc: Exception) -> None:
            self._show_commits(CommitPage([], 0, None))
            self._range.SetLabel("Could not read commits")
            self._range.GetContainingSizer().Layout()
            wx.MessageBox(f"Could not read commits:\n\n{exc}", "Git error", wx.OK | wx.ICON_ERROR, self)

        self._commits_load.run(
            lambda: git_service.list_commits(path, branch, revisions, only_branch, page * PAGE_SIZE, PAGE_SIZE),
            self._show_commits,
            on_error,
        )

    def _show_commits(self, result: CommitPage) -> None:
        self._only_branch.Enable(result.default_branch is not None)
        self._only_branch.SetToolTip(
            f"Hide commits that are already in {result.default_branch}" if result.default_branch else ""
        )
        self._files_load.cancel()
        self._message.Clear()
        self._files.set_files([])
        # Selects the first commit, which loads its details.
        self._commits.set_commits(result.commits, self._settings.get_relative_dates())

        first = self._page * PAGE_SIZE
        last = first + len(result.commits)
        self._range.SetLabel(f"{first + 1:,}–{last:,} of {result.total:,}" if result.commits else "No commits")
        self._previous_btn.Enable(self._page > 0)
        self._next_btn.Enable(last < result.total)
        self._range.GetContainingSizer().Layout()

    def _on_commit_selected(self, event: wx.ListEvent) -> None:
        commit = self._commits.commits[event.GetIndex()]
        path = self._project.path
        self._message.SetValue(_describe(commit))
        self._files.set_files([])

        def on_error(exc: Exception) -> None:
            self._message.AppendText(f"\n\nCould not read the changed files:\n{exc}")

        self._files_load.run(
            lambda: git_service.list_changed_files(path, commit), self._files.set_files, on_error
        )


def _describe(commit: Commit) -> str:
    lines = [
        commit.message,
        "",
        f"Commit: {commit.hash}",
        f"Author: {commit.author} <{commit.author_email}>",
        f"Date: {format_timestamp(commit.authored_at, False, 0)}",
    ]
    if (commit.committer, commit.committed_at) != (commit.author, commit.authored_at):
        lines.append(f"Committed: {format_timestamp(commit.committed_at, False, 0)} by {commit.committer}")
    if len(commit.parents) > 1:
        lines.append(f"Merge of: {' '.join(parent[:7] for parent in commit.parents)} (changes are relative to the first)")
    return "\n".join(lines)
