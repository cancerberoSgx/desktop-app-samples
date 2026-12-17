# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A wxPython desktop app for browsing local git repositories. The user keeps a list of
**projects** (git folders) and opens one to see its **git views**, one tab each. Only
"Branches" exists so far; commits, tags, changes and remotes are planned. Templated from
the sibling `my-redis-viewer`, without profiles or data sources.

Product decisions, don't reverse without asking:
- **Read-only:** nothing may modify a repository.
- **No sidebar,** and About is only in the Help menu.
- `git` is assumed to be installed.

## Commands

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r test/requirements.txt
.venv/bin/python main.py
.venv/bin/pytest test/
.venv/bin/pyinstaller --noconfirm mygitviewer.spec   # always the .spec, never main.py
```

## Architecture

- `app/frame.py` - composition root: opens SQLite, runs migrations, builds repositories,
  and switches a `wx.Simplebook` between the navigation levels: `ProjectsPage` >
  `ProjectPage` > `BranchPage`.
- `app/repositories.py` - plain SQL, one class per concept. Use only from the UI thread.
- `app/git_service.py` - the only module that runs `git`. No wx, no SQLite. Every function
  blocks, so UI code calls it through `AsyncTaskRunner` (`app/async_task.py`).
- `app/branch_table.py`, `app/branch_history.py`, `app/file_diff.py`,
  `app/formatting.py` - wx-free logic, so it can be tested.
- `app/branch_page.py` - branch details. The history tree picks the `git log` revisions
  that the paginated commits table shows (`HistoryEvent.revisions`).
- `app/diff_dialog.py` - modal diff of one file, on `wx.stc` editors. `app/syntax.py` maps
  file names to the lexers built into `wx.stc`: add languages there.
- `app/project_page.py` - project header plus the tabs. To add a git view, write a panel
  with the same methods as `BranchesView` and add it to `_views`. With more views,
  consider loading only the visible tab: currently all load on open.

Details worth knowing:
- `AsyncTaskRunner` ignores `run()` while busy. Loads that a newer one can supersede
  use a fresh runner each time and drop outdated results by id: use `LatestLoad`.
- Git output that gets parsed must not depend on the user's git config: see `_LOG`.
- Rebases are only known from the branch's reflog; history doesn't record them.
- Branch creation dates are read straight from the first line of each reflog file, chosen
  because it's the fastest source. See the README for what `~` and `—` mean.
- `_git_env()` removes inherited `GIT_DIR` etc., and PyInstaller's `LD_LIBRARY_PATH`.
- A project's `path` is the repository root as git reports it, and is unique.
- "Reopen last project" uses `last_project_id`, which is cleared on going back to the list.

## Conventions shared with the sibling apps

- Migrations: add a new numbered `.sql` file, never edit an applied one.
- `VERSION` is the version's source of truth; bump it with the repo root's
  `scripts/bump-app-version.py`.
- The id `mygitviewer` must match in `app/app_icon.py`, the `.spec`, `aur/` and the icon
  files. After editing the SVG, run `scripts/generate_icons.py` (needs `rsvg-convert` and
  Pillow).
- No `docs/` homepage yet. When adding one, also copy the "Stamp version label" steps from
  `my-redis-viewer-build.yml`.
