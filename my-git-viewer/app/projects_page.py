import os
from typing import Callable, List, Optional

import wx

from .models import Project
from .project_dialog import ProjectDialog
from .repositories import ProjectRepository


def matches_search(project: Project, search: str) -> bool:
    """Every word of `search` appears in the name, folder or description."""
    text = "\n".join((project.name, project.path, project.description or "")).casefold()
    return all(word in text for word in search.casefold().split())


class ProjectsPage(wx.Panel):
    """Start screen: the list of projects, with search and CRUD. Typing,
    arrow keys and Enter work straight from the search box."""

    def __init__(
        self,
        parent: wx.Window,
        repository: ProjectRepository,
        on_open: Callable[[Project], None],
    ) -> None:
        super().__init__(parent)
        self._repository = repository
        self._on_open_project = on_open
        self._all: List[Project] = []
        self._missing_ids = set()
        self._visible: List[Project] = []

        toolbar = wx.BoxSizer(wx.HORIZONTAL)
        self._search = wx.SearchCtrl(self, size=(300, -1), style=wx.TE_PROCESS_ENTER)
        self._search.ShowCancelButton(True)
        self._search.SetDescriptiveText("Search projects")
        toolbar.Add(self._search, 0, wx.ALIGN_CENTER_VERTICAL)
        toolbar.AddStretchSpacer()
        self._open_btn = wx.Button(self, label="Open")
        self._new_btn = wx.Button(self, label="New...")
        self._edit_btn = wx.Button(self, label="Edit...")
        self._delete_btn = wx.Button(self, label="Delete")
        for button in (self._new_btn, self._edit_btn, self._delete_btn, self._open_btn):
            toolbar.Add(button, 0, wx.LEFT, 8)

        self._list = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.BORDER_SUNKEN)
        self._list.InsertColumn(0, "Name", width=220)
        self._list.InsertColumn(1, "Folder", width=400)
        self._list.InsertColumn(2, "Description", width=340)

        self._empty = wx.StaticText(self, style=wx.ALIGN_CENTRE_HORIZONTAL)
        self._empty.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))

        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(toolbar, 0, wx.EXPAND | wx.ALL, 12)
        outer.Add(self._empty, 0, wx.EXPAND | wx.ALL, 24)
        outer.Add(self._list, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.SetSizer(outer)

        self._search.Bind(wx.EVT_TEXT, lambda event: self._refresh_list())
        self._search.Bind(wx.EVT_SEARCHCTRL_CANCEL_BTN, lambda event: self._search.SetValue(""))
        self._search.Bind(wx.EVT_TEXT_ENTER, self._on_open)
        self._search.Bind(wx.EVT_SEARCHCTRL_SEARCH_BTN, self._on_open)
        self._search.Bind(wx.EVT_CHAR_HOOK, self._on_search_key)
        self._open_btn.Bind(wx.EVT_BUTTON, self._on_open)
        self._new_btn.Bind(wx.EVT_BUTTON, self._on_new)
        self._edit_btn.Bind(wx.EVT_BUTTON, self._on_edit)
        self._delete_btn.Bind(wx.EVT_BUTTON, self._on_delete)
        self._list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self._on_open)
        self._list.Bind(wx.EVT_LIST_ITEM_SELECTED, lambda event: self._update_buttons())
        self._list.Bind(wx.EVT_LIST_ITEM_DESELECTED, lambda event: self._update_buttons())

        self.reload()

    def focus_search(self) -> None:
        self._search.SetFocus()

    def reload(self, select_id: Optional[int] = None) -> None:
        """Re-read the projects and re-check which folders exist."""
        self._all = self._repository.list()
        self._missing_ids = {project.id for project in self._all if not os.path.isdir(project.path)}
        self._refresh_list(select_id)

    def _refresh_list(self, select_id: Optional[int] = None) -> None:
        if select_id is None:
            selected = self._selected()
            select_id = selected.id if selected else None

        search = self._search.GetValue()
        self._visible = [project for project in self._all if matches_search(project, search)]
        gray = wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT)

        self._list.DeleteAllItems()
        select_row = 0
        for row, project in enumerate(self._visible):
            missing = project.id in self._missing_ids
            self._list.InsertItem(row, project.name)
            self._list.SetItem(row, 1, f"{project.path} (not found)" if missing else project.path)
            self._list.SetItem(row, 2, " ".join((project.description or "").split()))
            if missing:
                self._list.SetItemTextColour(row, gray)
            if project.id == select_id:
                select_row = row
        if self._visible:
            self._select_row(select_row)

        self._empty.SetLabel(
            "No projects match the search." if self._all else "No projects yet. Use New... to add a git folder."
        )
        self._empty.Show(not self._visible)
        self._list.Show(bool(self._visible))
        self.Layout()
        self._update_buttons()

    def _select_row(self, row: int) -> None:
        self._list.Select(row)
        self._list.Focus(row)

    def _selected(self) -> Optional[Project]:
        row = self._list.GetFirstSelected()
        return self._visible[row] if 0 <= row < len(self._visible) else None

    def _update_buttons(self) -> None:
        has_selection = self._selected() is not None
        for button in (self._open_btn, self._edit_btn, self._delete_btn):
            button.Enable(has_selection)

    def _on_search_key(self, event: wx.KeyEvent) -> None:
        step = {wx.WXK_DOWN: 1, wx.WXK_UP: -1}.get(event.GetKeyCode())
        if step is None or not self._visible:
            event.Skip()
            return
        row = self._list.GetFirstSelected() + step
        self._select_row(max(0, min(row, len(self._visible) - 1)))

    def _on_open(self, event: wx.CommandEvent) -> None:
        project = self._selected()
        if project is None:
            return
        if not os.path.isdir(project.path):
            wx.MessageBox(
                f"Folder not found:\n\n{project.path}\n\nUse Edit... to point the project at its new location.",
                "Folder not found",
                wx.OK | wx.ICON_WARNING,
                self,
            )
            self.reload()
            return
        self._on_open_project(project)

    def _on_new(self, event: wx.CommandEvent) -> None:
        with ProjectDialog(self, self._repository.get_by_path) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                created = self._repository.create(dialog.get_project())
                # Otherwise an active search could hide the new project.
                self._search.ChangeValue("")
                self.reload(select_id=created.id)

    def _on_edit(self, event: wx.CommandEvent) -> None:
        project = self._selected()
        if project is None:
            return
        with ProjectDialog(self, self._repository.get_by_path, project) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                self._repository.update(dialog.get_project())
                self.reload(select_id=project.id)

    def _on_delete(self, event: wx.CommandEvent) -> None:
        project = self._selected()
        if project is None:
            return
        answer = wx.MessageBox(
            f'Remove "{project.name}" from the list?\n\nThe folder and its files are not touched.',
            "Confirm delete",
            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING,
            self,
        )
        if answer == wx.YES:
            self._repository.delete(project.id)
            self.reload()
