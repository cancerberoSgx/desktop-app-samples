# My Git Viewer

A read-only desktop app, built with [wxPython](https://wxpython.org), for browsing
local git repositories.

- **Projects:** a searchable list of git folders, each with a name and an optional
  description. Type to search, arrow keys to pick, Enter to open. Deleting a project
  only removes it from the list; the folder is never touched.
- **Branches:** every local branch with its creation date, last update, last commit
  and author. Click a header to sort; filter by name, creation and update date. The
  current branch is in bold.

Requires `git` on the `PATH`.

## Branch creation dates

Git doesn't record when a branch was created, so "Created" comes from the oldest entry
of the branch's local reflog:

- a plain date: the reflog still has the creation itself
- `~`: older entries have expired (after 90 days by default), so it's at least that old
- `—`: no reflog, or the repository uses git's newer `reftable` storage

In a clone, it's the date the branch was created in that clone.

## Data storage

Projects and preferences live in `~/.my-git-viewer/my-git-viewer.db` (SQLite), created
on first run. To change the schema, add a numbered `.sql` file to `app/db/migrations/`.

## Setup and run

```bash
python3 -m venv .venv
source .venv/bin/activate      # on Windows: .venv\Scripts\activate
pip install -r requirements.txt
python3 main.py
```

Tests: see [test/README.md](test/README.md).

## Packaging

- **Arch Linux:** `aur/PKGBUILD`, see `/AUR.md` at the repo root.
- **Standalone executables:** built with PyInstaller on each target OS, into
  `dist/mygitviewer/` (distribute the whole folder):

  ```bash
  pip install pyinstaller
  pyinstaller --noconfirm mygitviewer.spec
  ```

  `.github/workflows/my-git-viewer-build.yml` does this for Linux, Windows and macOS.
  See "Versioning" in the root `README.md` for releases.
