import sqlite3
from typing import List, Optional

from .models import Project

LAST_PROJECT_SETTING_KEY = "last_project_id"
REOPEN_LAST_PROJECT_SETTING_KEY = "reopen_last_project"
RELATIVE_DATES_SETTING_KEY = "relative_dates"
DIFF_SIDE_BY_SIDE_SETTING_KEY = "diff_side_by_side"


class ProjectRepository:
    """CRUD for `projects` (pure SQL against SQLite). Never touches the
    project folders themselves - reading them is app/git_service.py's job."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def create(self, project: Project) -> Project:
        with self._conn:
            cursor = self._conn.execute(
                "INSERT INTO projects (name, path, description) VALUES (?, ?, ?)",
                (project.name, project.path, project.description),
            )
        project.id = cursor.lastrowid
        return project

    def list(self) -> List[Project]:
        rows = self._conn.execute("SELECT * FROM projects ORDER BY name COLLATE NOCASE, path").fetchall()
        return [self._row_to_project(row) for row in rows]

    def get(self, project_id: int) -> Optional[Project]:
        row = self._conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._row_to_project(row) if row else None

    def get_by_path(self, path: str) -> Optional[Project]:
        row = self._conn.execute("SELECT * FROM projects WHERE path = ?", (path,)).fetchone()
        return self._row_to_project(row) if row else None

    def update(self, project: Project) -> None:
        with self._conn:
            self._conn.execute(
                "UPDATE projects SET name = ?, path = ?, description = ? WHERE id = ?",
                (project.name, project.path, project.description, project.id),
            )

    def delete(self, project_id: int) -> None:
        with self._conn:
            self._conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> Project:
        return Project(id=row["id"], name=row["name"], path=row["path"], description=row["description"])


class SettingsRepository:
    """Key/value app settings (pure SQL against SQLite): the preferences,
    plus which project was open when the app was last closed."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn

    def get(self, key: str) -> Optional[str]:
        row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set(self, key: str, value: Optional[str]) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def _get_bool(self, key: str, default: bool) -> bool:
        value = self.get(key)
        return default if value is None else value == "1"

    def get_last_project_id(self) -> Optional[int]:
        value = self.get(LAST_PROJECT_SETTING_KEY)
        return int(value) if value is not None else None

    def set_last_project_id(self, project_id: Optional[int]) -> None:
        self.set(LAST_PROJECT_SETTING_KEY, str(project_id) if project_id is not None else None)

    def get_reopen_last_project(self) -> bool:
        return self._get_bool(REOPEN_LAST_PROJECT_SETTING_KEY, default=True)

    def set_reopen_last_project(self, reopen: bool) -> None:
        self.set(REOPEN_LAST_PROJECT_SETTING_KEY, "1" if reopen else "0")

    def get_relative_dates(self) -> bool:
        return self._get_bool(RELATIVE_DATES_SETTING_KEY, default=True)

    def set_relative_dates(self, relative: bool) -> None:
        self.set(RELATIVE_DATES_SETTING_KEY, "1" if relative else "0")

    def get_diff_side_by_side(self) -> bool:
        return self._get_bool(DIFF_SIDE_BY_SIDE_SETTING_KEY, default=True)

    def set_diff_side_by_side(self, side_by_side: bool) -> None:
        self.set(DIFF_SIDE_BY_SIDE_SETTING_KEY, "1" if side_by_side else "0")
