import os
from typing import Callable, Optional

import wx

from . import git_service
from .async_task import AsyncTaskRunner
from .models import Project


class ProjectDialog(wx.Dialog):
    """Create/edit form for a Project. OK checks that the folder is a git
    repository, unless it's an existing project's unchanged folder (so a
    project whose folder went missing can still be renamed)."""

    def __init__(
        self,
        parent: wx.Window,
        find_by_path: Callable[[str], Optional[Project]],
        project: Optional[Project] = None,
    ) -> None:
        super().__init__(
            parent,
            title="Edit Project" if project else "New Project",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        self._find_by_path = find_by_path
        self._project = project
        self._result: Optional[Project] = None
        self._async = AsyncTaskRunner(self)
        # The name follows the folder until the user types their own.
        self._suggested_name = ""

        grid = wx.FlexGridSizer(cols=2, gap=(8, 10))
        grid.AddGrowableCol(1, 1)
        grid.AddGrowableRow(2, 1)

        grid.Add(wx.StaticText(self, label="Folder:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._folder = wx.DirPickerCtrl(
            self,
            path=project.path if project else "",
            message="Choose a git repository folder",
            style=wx.DIRP_USE_TEXTCTRL,
        )
        grid.Add(self._folder, 1, wx.EXPAND)

        grid.Add(wx.StaticText(self, label="Name:"), 0, wx.ALIGN_CENTER_VERTICAL)
        self._name_ctrl = wx.TextCtrl(self, value=project.name if project else "")
        grid.Add(self._name_ctrl, 1, wx.EXPAND)

        grid.Add(wx.StaticText(self, label="Description:"), 0, wx.TOP, 4)
        self._description_ctrl = wx.TextCtrl(
            self, value=(project.description or "") if project else "", style=wx.TE_MULTILINE, size=(-1, 80)
        )
        grid.Add(self._description_ctrl, 1, wx.EXPAND)

        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(grid, 1, wx.EXPAND | wx.ALL, 16)
        outer.Add(self.CreateButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 16)
        self.SetSizer(outer)
        self.Fit()
        self.SetMinSize((440, self.GetSize().height))
        self.SetSize((560, self.GetSize().height))
        self.CentreOnParent()

        self._folder.Bind(wx.EVT_DIRPICKER_CHANGED, self._on_folder_changed)
        self.Bind(wx.EVT_BUTTON, self._on_ok, id=wx.ID_OK)

    def get_project(self) -> Optional[Project]:
        return self._result

    def _folder_path(self) -> str:
        text = self._folder.GetPath().strip()
        return os.path.abspath(os.path.expanduser(text)) if text else ""

    def _on_folder_changed(self, event: wx.FileDirPickerEvent) -> None:
        self._suggest_name(self._folder_path())

    def _suggest_name(self, path: str) -> None:
        if self._name_ctrl.GetValue() == self._suggested_name:
            self._suggested_name = os.path.basename(path)
            self._name_ctrl.ChangeValue(self._suggested_name)

    def _warn(self, message: str) -> None:
        wx.MessageBox(message, "Validation error", wx.OK | wx.ICON_WARNING, self)

    def _on_ok(self, event: wx.CommandEvent) -> None:
        path = self._folder_path()
        if not path:
            self._warn("Folder is required.")
            return
        if self._project is not None and path == self._project.path:
            self._finish(path)
            return
        self._async.run(
            work=lambda: git_service.resolve_repo_root(path),
            on_success=lambda root: self._on_root_resolved(path, root),
            on_error=lambda exc: self._warn(f"Can't use this folder as a git project:\n\n{exc}"),
            disable=[self.FindWindow(wx.ID_OK)],
        )

    def _on_root_resolved(self, path: str, root: str) -> None:
        if not os.path.samefile(path, root):
            answer = wx.MessageBox(
                f"This folder is inside the git repository:\n\n{root}\n\nUse the repository folder instead?",
                "Folder inside a repository",
                wx.YES_NO | wx.ICON_QUESTION,
                self,
            )
            if answer != wx.YES:
                return
            self._folder.SetPath(root)
            self._suggest_name(root)

        existing = self._find_by_path(root)
        if existing is not None and (self._project is None or existing.id != self._project.id):
            self._warn(f'This repository is already in the list as "{existing.name}".')
            return
        self._finish(root)

    def _finish(self, path: str) -> None:
        name = self._name_ctrl.GetValue().strip()
        if not name:
            self._warn("Name is required.")
            return
        self._result = Project(
            id=self._project.id if self._project else None,
            name=name,
            path=path,
            description=self._description_ctrl.GetValue().strip() or None,
        )
        self.EndModal(wx.ID_OK)
