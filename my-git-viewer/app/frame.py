import os
from typing import Optional

import wx

from app.app_icon import app_icon_bundle
from app.branch_page import BranchPage
from app.db.connection import get_connection
from app.db.migrator import run_migrations
from app.db.paths import migrations_dir
from app.models import Branch, Project
from app.preferences_dialog import PreferencesDialog
from app.project_page import ProjectPage
from app.projects_page import ProjectsPage
from app.repositories import ProjectRepository, SettingsRepository
from app.version import get_version

APP_TITLE = "My Git Viewer"
# Navigation levels, outermost first: projects > project > branch.
PROJECTS_PAGE, PROJECT_PAGE, BRANCH_PAGE = range(3)


class MainFrame(wx.Frame):
    """Composition root: opens the database, builds the repositories, and
    switches between the projects list, the opened project and its opened
    branch."""

    def __init__(self) -> None:
        super().__init__(None, title=APP_TITLE, size=(1100, 680))
        self.SetIcons(app_icon_bundle())

        conn = get_connection()
        run_migrations(conn, migrations_dir())
        self.project_repository = ProjectRepository(conn)
        self.settings_repository = SettingsRepository(conn)

        self.book = wx.Simplebook(self)
        self.projects_page = ProjectsPage(self.book, self.project_repository, on_open=self.open_project)
        self.project_page = ProjectPage(
            self.book, self.settings_repository, on_back=self.show_projects, on_open_branch=self.open_branch
        )
        self.branch_page = BranchPage(
            self.book, self.settings_repository, on_projects=self.show_projects, on_back=self.show_project
        )
        self.book.AddPage(self.projects_page, "Projects")
        self.book.AddPage(self.project_page, "Project")
        self.book.AddPage(self.branch_page, "Branch")

        self._project_title = APP_TITLE
        self._build_menu_bar()
        self.Centre()

        last_project = self._resolve_last_project()
        if last_project is not None:
            self.open_project(last_project)
        else:
            self.projects_page.focus_search()

    def _resolve_last_project(self) -> Optional[Project]:
        """The project that was open when the app was closed, if the
        preference is on and it's still usable."""
        project_id = self.settings_repository.get_last_project_id()
        if project_id is None or not self.settings_repository.get_reopen_last_project():
            return None
        project = self.project_repository.get(project_id)
        return project if project is not None and os.path.isdir(project.path) else None

    def open_project(self, project: Project) -> None:
        self.settings_repository.set_last_project_id(project.id)
        self._project_title = f"{project.name} - {APP_TITLE}"
        self.show_project()
        self.project_page.open_project(project)

    def show_project(self) -> None:
        """Back to the opened project, as it was left."""
        self.branch_page.close()
        self.SetTitle(self._project_title)
        self.book.ChangeSelection(PROJECT_PAGE)

    def open_branch(self, project: Project, branch: Branch) -> None:
        self.SetTitle(f"{branch.name} - {self._project_title}")
        self.book.ChangeSelection(BRANCH_PAGE)
        self.branch_page.open_branch(project, branch)

    def show_projects(self) -> None:
        self.branch_page.close()
        self.settings_repository.set_last_project_id(None)
        self.SetTitle(APP_TITLE)
        self.book.ChangeSelection(PROJECTS_PAGE)
        self.projects_page.reload()
        self.projects_page.focus_search()

    def _build_menu_bar(self) -> None:
        file_menu = wx.Menu()
        back_item = file_menu.Append(wx.ID_ANY, "Back\tAlt+Left", "Up one level")
        projects_item = file_menu.Append(wx.ID_ANY, "Projects\tCtrl+P", "Back to the projects list")
        refresh_item = file_menu.Append(wx.ID_REFRESH, "Refresh\tF5")
        file_menu.AppendSeparator()
        file_menu.Append(wx.ID_PREFERENCES, "Preferences...\tCtrl+,")
        file_menu.AppendSeparator()
        file_menu.Append(wx.ID_EXIT, "Exit\tAlt+F4")

        help_menu = wx.Menu()
        help_menu.Append(wx.ID_ABOUT, "About...")

        menu_bar = wx.MenuBar()
        menu_bar.Append(file_menu, "&File")
        menu_bar.Append(help_menu, "&Help")
        self.SetMenuBar(menu_bar)

        self.Bind(wx.EVT_MENU, self._on_back, back_item)
        self.Bind(wx.EVT_MENU, lambda event: self.show_projects(), projects_item)
        self.Bind(wx.EVT_MENU, self._on_refresh, refresh_item)
        self.Bind(wx.EVT_MENU, self._on_preferences, id=wx.ID_PREFERENCES)
        self.Bind(wx.EVT_MENU, lambda event: self.Close(), id=wx.ID_EXIT)
        self.Bind(wx.EVT_MENU, self._on_about, id=wx.ID_ABOUT)

    def _on_back(self, event: wx.CommandEvent) -> None:
        if self.book.GetSelection() == BRANCH_PAGE:
            self.show_project()
        elif self.book.GetSelection() == PROJECT_PAGE:
            self.show_projects()

    def _on_refresh(self, event: wx.CommandEvent) -> None:
        self.book.GetCurrentPage().reload()

    def _on_preferences(self, event: wx.CommandEvent) -> None:
        with PreferencesDialog(self, self.settings_repository) as dialog:
            if dialog.ShowModal() == wx.ID_OK:
                dialog.save()
                self.project_page.apply_preferences()
                self.branch_page.apply_preferences()

    def _on_about(self, event: wx.CommandEvent) -> None:
        wx.MessageBox(
            f"{APP_TITLE} {get_version()}\n\nBrowse the branches of your local git repositories.",
            f"About {APP_TITLE}",
            wx.OK | wx.ICON_INFORMATION,
            self,
        )
