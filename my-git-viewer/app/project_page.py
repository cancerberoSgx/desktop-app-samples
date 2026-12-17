from typing import Callable, Optional

import wx

from . import git_service
from .async_task import AsyncTaskRunner
from .branches_view import BranchesView
from .models import Branch, Project
from .repositories import SettingsRepository


class ProjectPage(wx.Panel):
    """One project: a header plus a tab per git view.

    To add a view, write a wx.Panel with TITLE, set_project(project),
    reload() and refresh_table() like BranchesView, and add it to `_views`.
    """

    def __init__(
        self,
        parent: wx.Window,
        settings_repository: SettingsRepository,
        on_back: Callable[[], None],
        on_open_branch: Callable[[Project, Branch], None],
    ) -> None:
        super().__init__(parent)
        self._project: Optional[Project] = None
        self._head_load_id = 0

        back_btn = wx.Button(self, label="← Projects")
        refresh_btn = wx.Button(self, label="Refresh")
        self._name = wx.StaticText(self, style=wx.ST_ELLIPSIZE_END)
        font = self._name.GetFont()
        font.SetPointSize(font.GetPointSize() + 4)
        self._name.SetFont(font.Bold())
        self._details = wx.StaticText(self, style=wx.ST_ELLIPSIZE_MIDDLE)
        self._details.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))

        titles = wx.BoxSizer(wx.VERTICAL)
        titles.Add(self._name, 0, wx.EXPAND)
        titles.Add(self._details, 0, wx.EXPAND | wx.TOP, 2)

        header = wx.BoxSizer(wx.HORIZONTAL)
        header.Add(back_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 16)
        header.Add(titles, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 16)
        header.Add(refresh_btn, 0, wx.ALIGN_CENTER_VERTICAL)

        notebook = wx.Notebook(self)
        self._views = [BranchesView(notebook, settings_repository, on_open_branch)]
        for view in self._views:
            notebook.AddPage(view, view.TITLE)

        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(header, 0, wx.EXPAND | wx.ALL, 12)
        outer.Add(notebook, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.SetSizer(outer)

        back_btn.Bind(wx.EVT_BUTTON, lambda event: on_back())
        refresh_btn.Bind(wx.EVT_BUTTON, lambda event: self.reload())

    def open_project(self, project: Project) -> None:
        self._project = project
        # SetLabelText, not SetLabel: "&" in a name isn't a mnemonic.
        self._name.SetLabelText(project.name)
        self._name.SetToolTip(project.description or project.name)
        self._details.SetLabelText(project.path)
        self._details.SetToolTip(project.path)
        self.Layout()
        self._load_head()
        for view in self._views:
            view.set_project(project)

    def reload(self) -> None:
        self._load_head()
        for view in self._views:
            view.reload()

    def apply_preferences(self) -> None:
        for view in self._views:
            view.refresh_table()

    def _load_head(self) -> None:
        project = self._project
        if project is None:
            return
        self._head_load_id += 1
        load_id = self._head_load_id

        def show(head: Optional[str]) -> None:
            if load_id == self._head_load_id:
                self._details.SetLabelText(f"{project.path}   •   {head}" if head else project.path)
                self.Layout()

        # On failure just omit it: the views report the same git error.
        AsyncTaskRunner(self).run(
            work=lambda: git_service.get_head_label(project.path),
            on_success=show,
            on_error=lambda exc: show(None),
        )
