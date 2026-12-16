import sqlite3

import pytest

from app.db.migrator import run_migrations
from app.db.paths import migrations_dir
from app.models import Project


def test_project_crud(project_repo):
    zeta = project_repo.create(Project(None, "zeta", "/z"))
    alpha = project_repo.create(Project(None, "Alpha", "/a", "first"))

    assert project_repo.list() == [alpha, zeta]
    assert project_repo.get(alpha.id) == alpha
    assert project_repo.get_by_path("/z") == zeta

    zeta.name, zeta.path, zeta.description = "beta", "/b", "moved"
    project_repo.update(zeta)
    assert project_repo.get(zeta.id) == zeta

    project_repo.delete(alpha.id)
    assert project_repo.list() == [zeta]
    assert project_repo.get(alpha.id) is None


def test_project_path_is_unique(project_repo):
    project_repo.create(Project(None, "one", "/same"))
    with pytest.raises(sqlite3.IntegrityError):
        project_repo.create(Project(None, "two", "/same"))


def test_settings_defaults_and_roundtrip(settings_repo):
    assert settings_repo.get_last_project_id() is None
    assert settings_repo.get_reopen_last_project() is True
    assert settings_repo.get_relative_dates() is True

    settings_repo.set_last_project_id(7)
    settings_repo.set_reopen_last_project(False)
    settings_repo.set_relative_dates(False)
    assert settings_repo.get_last_project_id() == 7
    assert settings_repo.get_reopen_last_project() is False
    assert settings_repo.get_relative_dates() is False

    settings_repo.set_last_project_id(None)
    assert settings_repo.get_last_project_id() is None


def test_migrations_are_applied_once(sqlite_conn):
    run_migrations(sqlite_conn, migrations_dir())
    versions = [row[0] for row in sqlite_conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == ["0001_create_projects", "0002_create_settings"]
