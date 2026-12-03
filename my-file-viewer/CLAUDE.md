# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A wxPython desktop app: a performant local file explorer. Pin folders as
**favorites** in a collapsible left sidebar, open a folder to see its contents
in a sortable tree (Name, Size, Modified) - a second collapsible sidebar on
the right (`RightSidebar`) is the reserved home for future features, empty
today - expand a subfolder row to reveal
*its* contents in place, queried lazily only at the moment it's expanded - and
pick up where you left off - the last folder open is remembered in
preferences, same as whether the sidebar was collapsed. File > Settings...
opens a modal for app preferences - today just whether hidden files/folders
are shown (off by default). One or more rows can be selected at a time
(Shift+Up/Down/PageUp/PageDown/Home/End for a range, any of those without
Shift for a single row) - the status bar's rightmost field always reads
"Selected: N", with the current folder's "N item(s)" count in its own field
just to the left of it.

This project was templated from the sibling `my-redis-viewer` app for its overall
architecture (SQLite + migrations under `app/db/`, `AsyncTaskRunner` facade for
running blocking calls off the UI thread, repository-per-concept pattern,
collapsible sidebar, preferences/settings table) - but **profiles and datasources
were intentionally not carried over**: this is a single local file explorer, not
a multi-connection tool. `app/async_task.py` is copied verbatim (generic
infrastructure, nothing filesystem-specific in it) - same precedent as
`my-disk-viewer` carrying it over unchanged from `my-docker-viewer`.

## Commands

```bash
# Setup
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run
python3 main.py
python3 main.py <path>   # optional: open a folder, or a file (selected/scrolled
                          # into view) in its parent folder - relative or absolute

# Build a standalone executable (Linux/Windows/macOS - must build on the target OS)
.venv/bin/pip install pyinstaller     # once, into THIS project's venv
.venv/bin/pyinstaller --noconfirm myfileviewer.spec
./dist/myfileviewer/myfileviewer      # the runnable output - see packaging gotchas below
```

There is no linter or test suite configured in this repo yet.

## Architecture

### Startup wiring (`app/frame.py`)

`MainFrame.__init__` is the composition root: opens the single sqlite3 connection
(`app/db/connection.py`), runs pending migrations (`app/db/migrator.py`), builds
`FavoriteRepository`/`SettingsRepository` on top of that one connection plus the
stateless `FileSystemService`, then builds the sidebar + explorer page. There is
no dependency injection framework - everything is wired by hand in this one
place, same as `my-redis-viewer`. `_restore_last_folder()` runs at the end of
`__init__`, reopening whichever folder `SettingsRepository.get_last_folder_path()`
returns (falling back to the user's home directory if that path no longer exists
or on first run) - unless `main.py` was given a command-line path (see below),
which takes priority over restoring the last folder.

- **Command-line target**: `main.py` passes `sys.argv[1]` (if given) through
  as `MainFrame(initial_path=...)` - `myfileviewer <path>`, relative or
  absolute (relative resolves against the process's cwd at startup, same as
  any other CLI tool). `_restore_last_folder` tries
  `FolderExplorerPage.open_path(self._initial_path)` first when one was
  given; `open_path` is the one place that knows "a folder opens directly,
  a file opens via its *parent* folder with the file selected and scrolled
  into view" (`open_folder(..., select_path=...)`, same mechanism
  `try_paste_navigate`'s Enter handler already uses for a pasted file path -
  both funnel through `open_path` rather than duplicating the
  is-it-a-file-or-a-folder check). A CLI path that doesn't resolve to
  anything real (typo, since-deleted target) falls through to the normal
  last-folder-or-home fallback silently, no error popup - the same
  "don't be more disruptive than a stale remembered folder already is"
  convention `_restore_last_folder` already followed before this existed.

### No wx.Simplebook / page-switching sidebar

Unlike `my-redis-viewer`'s `Sidebar`, which drives a `wx.Simplebook` between a
fixed set of pages (Profiles/Data Sources/About), `FavoritesSidebar` doesn't
switch pages - there's only one main screen, `FolderExplorerPage`. The sidebar's
job is a dynamic list of favorite-folder shortcuts: clicking one calls
`FolderExplorerPage.open_folder(path)` on the same, single page instance. "About"
is a plain `wx.MessageBox` off the Help menu instead of a dedicated page, since
there was nothing else worth a whole screen for it.

### Right sidebar (`app/right_sidebar.py`, `RightSidebar`)

A second, independent sidebar on the right of `explorer_page` in
`MainFrame.root_sizer` - collapsible the same way, and persisted the same
way, as the left `FavoritesSidebar`. Its first real section, Patterns (a
glob filter over the folder tree - see the Glob pattern filter section
below), lives here the same way `FavoritesSidebar`'s favorites
list/empty-state are one section among several; future features get added
the same way, one section at a time. A separate class rather than a
second mode of `FavoritesSidebar`, since whatever lives here has nothing
to do with favorites - two independent sidebars, not one sidebar wearing
two hats.

- **Its own setting, independent of the left sidebar's**
  (`SettingsRepository.get_right_sidebar_collapsed`/
  `set_right_sidebar_collapsed`, key `right_sidebar_collapsed`, same
  "no row yet -> `False`/expanded" default as `get_sidebar_collapsed`) -
  collapsing one sidebar has no effect on the other's persisted state or
  current on-screen state. `MainFrame.__init__` applies both independently
  right after building both sidebars, the same `if get_..._collapsed():
  sidebar.set_collapsed(True)` shape for each.

- **The toggle arrow points the mirrored direction** from
  `FavoritesSidebar`'s: expanded shows "»" (pointing right, towards this
  sidebar's own outer edge - the direction it collapses towards),
  collapsed shows "«" (pointing left, back towards the main content - the
  direction expanding it reveals) - the reverse of the left sidebar's
  "«"/"»", since collapsing/expanding happens towards the opposite screen
  edge. The toggle button itself is aligned left in its row (bordering the
  main content on this side), not right like `FavoritesSidebar`'s.

- **Patterns section**: a `wx.TextCtrl` (`RightSidebar._pattern_input`)
  plus Apply/Clear buttons - Enter in the box (`wx.TE_PROCESS_ENTER` +
  `EVT_TEXT_ENTER`) does the same thing Apply does. `RightSidebar` itself
  never decides what a pattern means or which rows match it - same
  "report intent, let the caller render/apply" split as
  `FavoritesSidebar`'s `on_select`/`on_remove`: `on_apply_pattern(text)`
  fires with the box's current text on Apply/Enter *and* on Clear (an
  empty string, rather than a separate callback shape) -
  `MainFrame._on_apply_pattern` is the one place that actually persists it
  and tells `FolderExplorerPage` to filter with it. `set_pattern` prefills
  the box (called once at startup with whatever was persisted) via
  `ChangeValue`, not `SetValue` - there's no `EVT_TEXT` binding here to
  worry about either way (Apply is always an explicit action, never a
  live-as-you-type filter the way quick search's box is), but `ChangeValue`
  is the right one to reach for whenever firing the event would be purely
  incidental.

### Glob pattern filter (right sidebar's Patterns section, `app/glob_match.py`, `FolderTreeCtrl.set_glob_pattern`)

A second, independent filter over the folder tree - filter by a glob
pattern (`*.py`, `src/**/*.py`, `node_modules/**/*`) instead of (or
alongside) quick search's by-name substring filter. Applying a pattern
(Apply button, or Enter in the Patterns box) re-filters the currently open
folder's already-loaded top-level listing - no new `FileSystemService`
call, same "the pattern only changes which already-fetched rows are
displayed" principle as quick search. **A subfolder's contents are only
ever matched against the pattern once that subfolder is actually
expanded** (the human spec's explicit requirement) - `FolderTreeCtrl`'s
existing lazy-expand machinery already gives this for free, since
`_filtered_sorted` (see below) is what every row-building call site
(`_rebuild_all`, `_build_node`, `_on_children_loaded`) goes through
regardless of *why* it's building a given level.

- **Matched against a path *relative to the currently open folder*, not
  the whole filesystem** (`FolderTreeCtrl._rel_segments`,
  `os.path.relpath(entry.path, self._root_path)`) - "src" in a typed
  pattern always means the top-level `src` folder of whatever's currently
  open, never an absolute path. `_root_path` is updated on every
  `set_root_entries` (so "relative to what" stays correct after
  navigating), but - unlike quick search's words, which reset on every
  navigation - **the pattern itself deliberately survives navigating to a
  different folder**: it's a persistent viewing mode the user turns
  on/off from the sidebar, not a transient search session, so
  `set_root_entries` never clears `_glob_pattern_segments`. It also
  survives an app restart: `SettingsRepository.get_glob_pattern`/
  `set_glob_pattern` (key `glob_pattern`, `None` when never set/cleared -
  same free-text convention as `get_last_folder_path`, not the boolean
  flags elsewhere in this class) persist it, and `MainFrame.__init__`
  seeds it straight into `FolderExplorerPage`'s constructor (which passes
  it on into `FolderTreeCtrl`'s own constructor - there's nothing to
  "apply" yet before the first folder even loads) as well as into
  `RightSidebar.set_pattern`, so both the view and the sidebar's own box
  come back exactly as they were left.

- **Matching rules live in `app/glob_match.py`, not `FileSystemService`** -
  pure text/logic with no filesystem I/O of its own, the same reasoning
  that already keeps `formatting.py` a separate module rather than a
  `FileSystemService` method. `normalize_pattern` splits a pattern into
  `"/"`-separated segments, with two rules layered on top of ordinary
  per-segment globbing (`*`/`?`/`[seq]`, via `fnmatch`, case-insensitively
  - same convention as quick search): `**` matches zero or more *whole*
  segments (`full_match`/`could_match_descendant`'s recursive "skip it, or
  consume one segment and stay on it" pattern - the same semantics as
  Python's own `glob.glob(pattern, recursive=True)`), and a pattern with
  no `"/"` at all is implicitly anchored with a leading `"**/"`, so
  `*.py`/`*foo*` match a name at *any* depth rather than only at the top
  level - the same convention `.gitignore`/`ripgrep --glob` use for a
  bare, unslashed pattern.

- **A folder can be kept open as a navigable ancestor from the pattern
  text alone, with no need for it to have ever been expanded**
  (`FolderTreeCtrl._glob_reachable` / `glob_match.could_match_descendant`)
  - this is what lets `src/**/*.py` show `src` itself, still collapsed,
  the moment the pattern is applied, rather than only ever revealing it
  once something has already been expanded into visibility by hand (which
  would make the pattern useless for finding anything not already
  visible). This is a real, structural difference from quick search's own
  "keep as ancestor" rule, which can only ever look at children it's
  already fetched - a glob pattern's reachability needs no loaded content
  at all, since it's a pure function of the pattern text and the folder's
  own path.

  - **Only files, not folders, ever get this leniency withheld** -
    `FolderTreeCtrl._is_kept` (the one combined "should this row be
    built" predicate both filters funnel through) always requires an
    actual file to satisfy *every* active filter directly
    (`_row_self_matches`, a file has no descendants to explore further),
    but for a *folder*, a glob pattern's own reachability proof decides
    its fate on its own whenever one is active - even if quick search is
    *also* active and hasn't (and, being unexpanded, can't yet have)
    confirmed a name match inside it. The alternative - requiring *both*
    filters to already have loaded proof before keeping a folder open -
    would make a folder permanently unreachable the instant a glob
    pattern is layered on top of quick search, since quick search alone
    never speculatively opens an unloaded folder to go looking (by
    original design) - nothing would ever supply that missing proof.
    Only when *no* glob pattern is active does quick search's own,
    stricter "loaded and expanded children, recursively" rule apply -
    the exact same rule as before this feature existed, so quick search
    used on its own is completely unaffected.

- **No highlighting for glob matches** - unlike quick search's ‹bracketed›
  substrings, a glob-matched row's Name column is left exactly as-is.
  Nothing in the spec asked for it, and a glob match is about the whole
  relative *path*, not a substring of the displayed name, so there's no
  single obviously-correct span to bracket the way there is for quick
  search's per-word name matching.

### Repository pattern

One `<Concept>Repository` class per concept (`FavoriteRepository`,
`SettingsRepository`, both in `app/repositories.py`), each doing plain SQL
against the shared `sqlite3.Connection` (row_factory is `sqlite3.Row`) - the
same convention as `my-redis-viewer`. `FavoriteRepository.add_folder` is
idempotent (favoriting an already-favorited path returns the existing row rather
than raising the `path` column's UNIQUE constraint violation) since the toolbar
button toggles Add/Remove based on membership, not an explicit "already a
favorite" error path.

### The "service" pattern: `FileSystemService` (`app/file_system_service.py`)

This is the concept the human's spec explicitly asked to keep obvious for future
extension: **every folder action lives in `FileSystemService`, as a plain
blocking method, and every call site invokes it through `AsyncTaskRunner`
(`app/async_task.py`), never directly from a `wx.EVT_*` handler.** Today it has
one method, `list_folder(path)`; every future action (rename, delete, copy/move,
create folder, recursive folder size, glob-based search, more file
details/columns) belongs here as its own method, called the same way -
`FolderExplorerPage._load_current_folder` is the reference usage:

```python
self._async.run(
    work=lambda: self._file_service.list_folder(path),
    on_success=lambda listing: self._on_folder_loaded(path, listing),
    on_error=lambda exc: self._on_folder_load_error(str(exc)),
    on_done=self._on_load_done,
    disable=[self._open_btn, self._up_btn],
)
```

`FileSystemService` is stateless (no sqlite connection, no cache) - unlike
`FavoriteRepository`/`SettingsRepository`, it only ever talks to the OS
filesystem, so it needs nothing injected beyond the arguments each call takes.

### Blocking filesystem calls must go through `AsyncTaskRunner` (copied from `my-redis-viewer`)

Even a "cheap" `os.scandir`/`os.stat` pass can stall for seconds on a
network-mounted or otherwise slow folder, and future actions (recursive size,
glob search across a large tree) will be much more expensive - so **every
`FileSystemService` method is invoked through `AsyncTaskRunner`, never called
synchronously.** This is the same facade and the same rules as
`my-redis-viewer`'s (see that project's CLAUDE.md for the original rationale):
one instance per page (`self._async = AsyncTaskRunner(self)`), a second `run()`
call while one is in flight is ignored (no re-entrancy guard needed on top),
`disable=[...]` should list the triggering widgets, and callbacks
(`on_success`/`on_error`/`on_done`) always land back on the UI thread via
`wx.CallAfter` under the hood - so it's safe to touch widgets and the sqlite
connection from inside them, but never from inside `work`.

- **Stale-result guard**: every `on_success` callback that touches shared state
  first checks the path/id it was called for still matches what's currently
  open (`if path != self._current_path: return` in
  `FolderExplorerPage._on_folder_loaded`) - guards against a slow background
  listing landing after the user already navigated elsewhere. The per-row
  equivalent for a lazily-expanded subfolder is `FolderTreeCtrl._Node` itself
  (see below): `_on_children_loaded` checks `node.wx_item is not None` rather
  than a path/id, since the node object - not a path string - is what a
  slow expand's callback closure actually captures.

- **Per-expand throwaway `AsyncTaskRunner`, not the shared one**: expanding a
  row goes through `FileSystemService.list_folder` too, but via a fresh
  `AsyncTaskRunner(self)` created on the spot in
  `FolderExplorerPage._on_expand_folder`, not the page's shared `self._async`.
  Several rows can be expanded before the first fetch lands, and `self._async`
  (used for top-level folder navigation) only runs one job at a time - reusing
  it here would silently drop all but the first concurrent expand, leaving
  those rows stuck on "Loading…" forever.

### Folder contents tree (`app/folder_tree_ctrl.py`)

`FolderTreeCtrl` is a `wx.dataview.TreeListCtrl` - top-level items are the
currently open folder's immediate children, same as before, but a subfolder
row can be expanded in place to reveal *its* immediate children instead of
navigating away from it. Four columns today (Name, Extension, Size,
Modified); more (glob match, ...) are meant to be added to
`_COLUMNS`/`_SORT_KEYS` alongside `FileEntry` gaining the backing field.
Clicking a header sorts by it, click again to reverse.

- **Extension column** - `FileEntry.extension` is a `@property` (not a
  stored field) derived from `name`/`is_dir` via `models.file_extension`
  (`os.path.splitext`, so `"archive.tar.gz"` is `.gz`, matching Python's own
  convention rather than trying to guess multi-part extensions) - a folder's
  is always `""`. The same `file_extension` helper backs
  `FileSystemService.get_properties`' `FileProperties.extension`, so the
  tree's Extension column and the Properties dialog's Extension field can
  never disagree on what "the extension" means for a given name. Sorting on
  this column (`_SORT_KEYS[COL_EXTENSION]`) always uses the real extension
  regardless of the "Show file extensions" setting below - see that
  bullet for why hiding it from the Name column is display-only and never
  touches sort order.

- **"Show file extensions" setting hides the suffix in the Name column
  only, never the Extension column** (`SettingsRepository.get_show_file_extensions`/
  `set_show_file_extensions`, key `show_file_extensions`, defaults `True` -
  same "default True" convention as `confirm_delete`) - `FolderTreeCtrl._name_label`
  is the one place that decides the Name column's actual displayed text,
  stripping `entry.extension` off the end when the setting is off;
  `entry.name`/`entry.path` and the dedicated Extension column are
  completely unaffected either way, since the whole point of a separate,
  always-populated Extension column would be defeated if turning this
  setting off also blanked it. `FolderExplorerPage.set_show_extensions`
  calls `FolderTreeCtrl.set_show_extensions`, which - unlike
  `set_show_hidden` - never reloads the folder or touches
  `FileSystemService` at all: every already-built row's Name column is
  just relabeled in place (`_relabel_names`, walking the whole cached
  `_Node` tree the same way `_snapshot_expanded`/`_remove_from_children`
  do), so toggling it preserves the scroll position, the expand state, and
  the current sort - there's nothing here that a full reload would even
  need to fix. `_build_node` and `apply_rename` (rename's row-text update -
  see below) both go through `_name_label` too, so a freshly-built or
  freshly-renamed row's Name column is never out of step with the current
  setting.

- **A folder's contents are only ever queried once it's expanded** - the
  whole point of this control. Expanding a row shows a single "Loading…"
  placeholder immediately (native `TL_...`/`EVT_TREELIST_ITEM_EXPANDING`
  behavior lets the arrow flip and the row open before the real data
  arrives), which `FolderTreeCtrl._on_children_loaded` swaps for the real
  children once `FolderExplorerPage`'s async fetch completes - each of
  *those* children that's itself a folder gets its own not-yet-loaded
  placeholder, so depth is unbounded but nothing below the currently-expanded
  rows is ever fetched. A `_Node`'s `children`/`loaded` act as a permanent
  cache: re-expanding an already-loaded folder, or re-sorting, never
  re-queries `FileSystemService` - see `_Node`'s docstring.

- **Sorting is fully hand-rolled, not `wx.dataview`'s native comparator-driven
  column sort** - a header click flips `_sort_column`/`_sort_ascending` (same
  state machine as the old flat-list control) and every currently-loaded
  level is rebuilt from the cached `_Node` tree. Two things pushed this away
  from the native mechanism, both found by hand-testing against a real
  `wx.App` (see "Verification performed"): the native sort's comparator gets
  called and `EVT_TREELIST_COLUMN_SORTED` does fire, but it does **not**
  reorder what `GetFirstChild`/`GetNextSibling` actually traverse, so relying
  on it would desync our own bookkeeping from the screen; and calling
  `TreeListCtrl.SetSortColumn()` - the obvious way to get the native sort-arrow
  header glyph - silently collapses every expanded row as a side effect, in
  this wx version. The header still shows a sort arrow, but drawn by hand
  (`_update_column_headers` appends "↑"/"↓" to the label via
  `ClearColumns()`/`AppendColumn()`), the same trick the old
  `FolderContentsCtrl` used for its plain `wx.ListCtrl`.

- **Folders always sort before files**, regardless of the active column or
  direction - the usual file-explorer convention. This is implemented as **two
  stable sorts**, not one sort keyed on `(group, value)`: first by the column's
  key (honoring `reverse=`), then a second `list.sort()` by group only (no
  `reverse=`). Combining both into a single `(group, value)` tuple with
  `reverse=True` would flip the group order too on a descending sort (files
  before folders) - relying on Python's sort being stable is what keeps the
  group order fixed while the value order still reverses. `FolderTreeCtrl`
  applies this per level (`_sorted`), not just at the top.

- **Keyboard**: Space toggles the selected row's expand/collapse state
  (`_toggle_selected_expand`), reusing `_on_item_expanding`'s lazy-load path
  rather than duplicating it - `TreeListCtrl.Expand()` fires
  `EVT_TREELIST_ITEM_EXPANDING` the same as an arrow click does, confirmed by
  hand-testing, so Space never needs its own fetch logic. Enter/double-click
  activation needed no new code at all: `wx.dataview.TreeListCtrl` already
  fires `EVT_TREELIST_ITEM_ACTIVATED` on the Enter key natively.

- **"Collapse all" button** (`FolderExplorerPage._collapse_all_btn`, next to
  the breadcrumb) calls `FolderTreeCtrl.collapse_all()`, which walks every
  loaded `_Node` and calls `Collapse()` on it - a UI-only operation, so the
  `_Node.children` cache is untouched and re-expanding afterwards still won't
  re-query `FileSystemService`. The button lives in its own row sizer
  (`breadcrumb_row`) alongside (not inside) `_breadcrumb_panel`, since
  `_rebuild_breadcrumb` calls `Clear(delete_windows=True)` on
  `_breadcrumb_sizer` on every navigation and would otherwise destroy it.

- **Expand/collapse state survives a re-sort** even though there's no
  `EVT_TREELIST_ITEM_COLLAPSED` to track it incrementally: right before
  `_rebuild_all` tears the wx tree down, `_snapshot_expanded` asks
  `IsExpanded()` on every currently-built node and stores the answer on the
  `_Node` itself, then the rebuild re-`Expand()`s whichever nodes came back
  `True`.

- **Multi-selection (`TL_MULTIPLE`)** - Up/Down/PageUp/PageDown/Home/End move
  a single selection; holding Shift with any of them extends a *range*
  selection instead; a plain click or keypress without Shift collapses back
  to a single selection. All of this is native GTK `TreeView` behavior that
  comes for free once `TL_MULTIPLE` is set in the constructor's `style=` -
  no custom key handling needed, confirmed by hand-testing with
  `wx.UIActionSimulator` (see "Verification performed"). The one thing
  `TL_MULTIPLE` requires everywhere: **never call `GetSelection()`
  (singular)** - it hard-asserts once `TL_MULTIPLE` is set - always
  `GetSelections()` (plural, `FolderTreeCtrl.get_selected_entries()`), even
  for "is exactly one thing selected" checks. `_toggle_selected_expand`
  (Space) and `_rebuild_all`'s selection-preserving `_reselect` were both
  updated to iterate every selected node, not just one, so a Space-expand or
  a re-sort acts on (or preserves) a whole multi-selection rather than
  silently collapsing it to a single row.

- **A hard "last Bind() wins" gotcha, specific to this wx build**: binding a
  *second* handler for the same `(event type, window)` pair - even on an
  unrelated widget like a plain `wx.Button`'s `EVT_BUTTON` - silently
  replaces the first handler instead of adding to it, confirmed by
  hand-testing (multiple independent repros, including two `Bind()` calls
  for `EVT_TREELIST_SELECTION_CHANGED` on the same `FolderTreeCtrl`, only the
  most-recently-bound one ever fires). This bit "Selected: N" for real: the
  fix was `FolderTreeCtrl` binding `EVT_TREELIST_SELECTION_CHANGED` to its
  own internal handler exactly once, in its own `__init__`, and
  `FolderExplorerPage` reacting to selection changes only through the
  `on_selection_changed` *callback* parameter (an ordinary function call,
  not a second `Bind()`) - see `FolderExplorerPage._on_tree_selection_changed`,
  which is what actually updates button states *and* forwards the count to
  `MainFrame`. **Never add a second `.Bind()` call for an event type another
  piece of code already binds on the same object** - route through a
  callback parameter instead, the way `on_activate_entry`/`on_expand_folder`/
  `on_selection_changed` already do.

- **Three-field status bar**: `MainFrame.CreateStatusBar(3)`, with
  `SetStatusWidths([-1, 220, 120])` - field 0 (the existing "Viewing:
  .../Ready" text) stretches, fields 1 ("N item(s)") and 2 ("Selected: N")
  are fixed-width, in that left-to-right order (the item count sits
  immediately left of "Selected: N", per the human's explicit layout
  request - it used to be a `_header_note` `wx.StaticText` next to the
  breadcrumb before moving here). `FolderTreeCtrl`'s `on_selection_changed(count)`
  callback still flows `FolderTreeCtrl` -> `FolderExplorerPage._on_tree_selection_changed`
  -> `MainFrame._on_selection_changed`, which calls
  `SetStatusText(f"Selected: {count}", 2)`. The item count flows the same
  way through a parallel callback, `on_item_count_changed(text)`: every
  place `FolderExplorerPage` used to call `self._header_note.SetLabel(...)`
  (a folder finishing loading, a delete changing the count, "Open a folder
  to see its contents." before any folder is open) now calls
  `self._on_item_count_changed(text)` instead, wired to
  `MainFrame._on_item_count_changed`, the only place that actually calls
  `SetStatusText(text, 1)` - the same "page reports, frame renders" split
  already used for selection count and folder-opened status text.

### Clipboard: copy path button, Edit > Copy Paths, paste-a-path navigation (`FolderExplorerPage`)

The breadcrumb row has one extra control beyond the clickable path segments
themselves - a copy button (`_copy_path_btn`, "⧉") that puts the currently
open folder's path on the clipboard. Two more clipboard actions live on the
`&Edit` menu instead of a button, since neither needs one: `wx.ID_COPY`
("Copy Paths\tCtrl+C") and `wx.ID_PASTE` ("Paste\tCtrl+V") -
`MainFrame._build_menu_bar` gives each its accelerator, so Ctrl+C/Ctrl+V work
from anywhere in the window (not just with a menu open), the same way
`Alt+F4` does for Exit. `_copy_path_btn` sits as a sibling of
`_breadcrumb_panel` in `breadcrumb_row`, same as `_collapse_all_btn`, so
`_rebuild_breadcrumb`'s `Clear(delete_windows=True)` never touches it.

- **Copy Paths (Ctrl+C)**: `MainFrame._on_copy_paths` (bound to `wx.ID_COPY`)
  calls `FolderExplorerPage.copy_selected_paths()`, which joins
  `FolderTreeCtrl.get_selected_entries()`'s `FileEntry.path` (already
  absolute - see `FileSystemService.list_folder`) one per line and puts that
  on the clipboard - a no-op if nothing is selected. Works for any number of
  selected rows, files and folders alike, since `get_selected_entries`
  already handles the whole multi-selection (see "Multi-selection" above),
  not just a single row.

- **Paste-a-path flow**: `MainFrame._on_paste` (bound to `wx.ID_PASTE`) calls
  `FolderExplorerPage.try_paste_navigate()`, the one entry point for this
  whole feature. It reads clipboard text (`_get_clipboard_text`) and checks
  whether it resolves to an existing file or folder (`_resolve_existing_path`
  - trims whitespace/surrounding quotes, expands `~`, then `os.path.exists`);
  anything else on the clipboard is silently ignored, since there's no other
  editable text field in this app for a plain Paste to make sense against.
  A resolving path swaps the breadcrumb for a focused `wx.TextCtrl` prefilled
  with it (`_enter_breadcrumb_edit_mode`) instead of navigating immediately -
  Enter confirms (`_on_breadcrumb_edit_enter`), Escape discards it and
  reverts to the normal breadcrumb without navigating
  (`_on_breadcrumb_edit_key_down`). Typing further edits before Enter also
  works, since it's a real, focused `wx.TextCtrl` - not read-only.

- **A file path selects the file, not just its folder**: on Enter,
  `_navigate_to_pasted_path` calls `open_folder` directly for a folder, or
  for a file, calls `open_folder(os.path.dirname(file_path),
  select_path=file_path)` - a new optional param on `open_folder` (still the
  one entry point every navigation funnels through). `_on_folder_loaded`
  applies `_pending_select_path` via `FolderTreeCtrl.select_path` once the
  listing for that folder actually lands, then clears it - a resolved file is
  always a *root* entry of the folder just opened, never a nested one, so
  `select_path` only ever needs to search `_roots`, no expanding involved.
  `open_folder` always assigns `_pending_select_path` (even `None` on every
  other call site) so a stale selection from an earlier paste can never leak
  into an unrelated later navigation.

- **Returning to the normal breadcrumb needs no separate "revert" step on
  Enter**: `open_folder` already calls `_rebuild_breadcrumb()` on every
  successful navigation, which is exactly what swaps the `wx.TextCtrl` back
  out for the normal clickable segments - `_navigate_to_pasted_path` doesn't
  need to do anything extra for that part. An Enter that *doesn't* resolve to
  a real path (the user edited it into nonsense) shows the same "not a
  folder"-style `wx.MessageBox` the rest of this page uses, then explicitly
  calls `_rebuild_breadcrumb()` itself, since no `open_folder` call happens
  in that path to do it automatically.

### Type-ahead find (`FolderTreeCtrl`, `FolderExplorerPage._search_box`)

Typing while the tree has focus - no shortcut key needed, just start
writing - jumps to and selects the first currently-*visible* row whose name
starts with what's been typed (case-insensitively), scrolling it into view.
A `wx.TextCtrl` (`FolderExplorerPage._search_box`), hidden until a search
starts, appears next to the breadcrumb (a sibling of `_breadcrumb_panel` in
`breadcrumb_row`, same slot family as the copy-path and collapse-all
buttons) and takes real keyboard focus - a visible blinking cursor, so it's
obvious the app is in type-ahead mode - the moment a search starts. From
then on the box, not the tree, owns every further keystroke: Down/Up cycle
to the next/previous match instead of moving the plain row selection,
Backspace edits the query natively, and Escape - or clicking *anywhere else
in the app* - cancels it, hiding the box and returning keyboard focus to the
tree.

- **A clean handoff, not a shared ownership**: `FolderTreeCtrl` only ever
  notices the *single keystroke that starts* a search (`_on_char`, bound to
  `EVT_CHAR`) and fires `on_search_started(first_char)` - from there,
  `FolderExplorerPage._search_box` takes real focus and owns literally
  every subsequent keystroke as normal, native `wx.TextCtrl` text editing
  (typing, Backspace, paste, ...). `FolderTreeCtrl`'s only other type-ahead
  surface is `search(text, advance=...)` (find/cycle a match among
  currently-visible rows) and `clear_search()` (drop the cycling state) -
  it never renders the box itself, tracks the query text, or handles
  Up/Down/Escape; those all live on `_search_box`'s own event handlers
  (`_on_search_box_text_changed`/`_on_search_box_key_down`). This is a
  bigger split than the usual "report intent, let the caller render"
  pattern elsewhere in this file (`on_selection_changed`/`on_context_menu`)
  specifically because the box needing *real OS keyboard focus* - not just
  a value to display - is what makes the cursor visible and what makes
  "click anywhere else cancels" work for free via `EVT_KILL_FOCUS`, instead
  of the tree having to reimplement text-editing (Backspace, cursor
  position, ...) itself.

- **`EVT_CHAR`, not `EVT_KEY_DOWN`, is what starts a search** (`_on_char`) -
  wx explicitly documents `EVT_KEY_DOWN`'s `GetUnicodeKey()` as normalized
  to the *uppercase* form of a letter key regardless of actual
  shift/caps-lock state, which would seed the box with `"R"` instead of
  `"r"` no matter how it was typed. `EVT_CHAR`'s `GetUnicodeKey()` is the
  real, case-correct character instead - and since the box is a genuine
  focused `wx.TextCtrl` for everything after that first character, every
  later keystroke is native text input anyway, with no case-normalization
  concern at all. Confirmed by hand-testing with `wx.UIActionSimulator`
  actually holding Shift for one letter and confirming the box displayed
  the mixed-case text exactly as typed.

- **No overlap between `_on_char` and `_on_key_down`'s existing
  Space/Delete/F2 handling**: `_on_key_down` already handles all three
  without calling `event.Skip()`, and an unskipped `EVT_KEY_DOWN` is what
  stops wx from ever generating a follow-up `EVT_CHAR` for that same
  keystroke (same mechanism already documented above for why Delete/F2
  don't double-fire against their File-menu accelerators) - so Space stays
  reserved for toggling a folder's expand state, never starting a search.
  `_on_char` additionally ignores Ctrl/Alt/Meta combinations and raw
  control-character codes defensively. Once a search has started, `_on_char`
  simply stops firing at all for as long as it lasts - EVT_CHAR only ever
  reaches whichever widget currently has focus, and that's the box now, not
  the tree.

- **Starting a search is deferred via `wx.CallAfter`, and the deferred
  handler is written to tolerate running more than once in a row** - shifting
  keyboard focus to `_search_box` *while* wx/GTK is still in the middle of
  dispatching the keystroke that triggered it proved unreliable by
  hand-testing with real `wx.UIActionSimulator` input: occasionally a
  fast-enough next keystroke still landed on the tree (and so came back
  through `_on_char`/`on_search_started` again) before the first
  keystroke's deferred focus shift had actually taken effect.
  `_start_or_continue_search` handles this directly rather than assuming it
  away: it checks whether the box is already shown and *appends* to its
  existing value in that case, instead of unconditionally overwriting it -
  so a burst of racing characters accumulates correctly regardless of
  exactly when the focus shift lands, rather than losing all but the last
  one. Confirmed by hand-testing: typing a full word rapidly via
  `wx.UIActionSimulator` reliably produced the complete word in the box
  across many repeated runs, where an earlier version (each deferred call
  unconditionally resetting the box's value) reproducibly lost characters.

- **Ending a search always funnels through one place** -
  `_on_search_box_kill_focus` - regardless of *why* it ends: Escape and
  emptying the box via Backspace both just call `self._list.SetFocus()`
  (moving focus to the tree), and clicking any other *focusable* widget
  moves focus there directly - all three are, at the wx level, simply "the
  box lost keyboard focus," so `EVT_KILL_FOCUS` is the one and only place
  `_hide_search_box` (hide the box, clear its text, `FolderTreeCtrl.clear_search()`)
  actually runs, rather than three separate copies of that logic.

  - **A click on a *non-focusable* widget is the one gap `EVT_KILL_FOCUS`
    doesn't cover** - a breadcrumb segment is a plain `wx.StaticText`, not
    a focusable control, so clicking one to navigate doesn't necessarily
    take keyboard focus away from the box first. `open_folder` (the one
    entry point every navigation funnels through) closes this gap directly
    with its own defensive `_hide_search_box()` call at the top - a no-op
    (via `_hide_search_box`'s own `IsShown()` guard) the far more common
    time the box has already been hidden via kill-focus by then. Confirmed
    by hand-testing: starting a real search, then calling `open_folder`
    the same way a breadcrumb-segment click does (no focus change first),
    correctly hides and clears the box.

- **Matches are tracked by `_Node` object identity, not by list index**
  (`search`'s `self._search_match_node`) - the set of currently-visible
  rows can change between keystrokes (an expand/collapse, a delete, a
  resort), so a stored index could easily end up pointing at the wrong row
  on the next Down/Up; a node reference that's no longer among the current
  matches (deleted, or its ancestor collapsed) is detected via `not in
  matches` and treated the same as starting a brand new search (jumps to
  the first, or last for a "previous" cycle, match) rather than crashing or
  landing somewhere nonsensical.

- **"Displayed" means currently-visible, not just currently-loaded**
  (`_visible_nodes_in_order`) - a folder that's loaded but *collapsed*
  contributes only itself to the walk, not its cached children, since
  those rows aren't actually on screen; expanding it makes its contents
  eligible for the next keystroke's search. Confirmed by hand-testing: a
  file inside a collapsed subfolder is not found by typing its name, but
  is found immediately after expanding that subfolder (still without
  re-querying `FileSystemService`, since the folder was already loaded -
  the walk just wasn't descending into it while collapsed).

### Quick search (Ctrl+P / File > Quick Search, `FolderTreeCtrl.set_quick_search`)

Ctrl+P or File > Quick Search puts the tree into a live filter-by-name mode -
unlike type-ahead find (typing on the tree, no shortcut needed), this is an
explicit mode the user opts into and back out of, and it filters the tree
rather than jumping to a match. Typing a single word ("foo") hides every row
whose name doesn't contain it (case-insensitive); typing several
space-separated words ("foo bar") keeps a row if its name contains *any* of
them (OR, not AND). Every surviving row's Name column brackets each matched
substring in `‹guillemets›`. Escape - or clicking anywhere else, same as
type-ahead find - exits quick search and restores the full, unfiltered
listing.

- **One box, two modes, not two boxes**: quick search reuses
  `FolderExplorerPage._search_box` - the exact same `wx.TextCtrl` type-ahead
  find already uses - rather than adding a second one, since the two only
  ever need to own the box's keystrokes one at a time anyway.
  `FolderExplorerPage._search_mode` ("find" or "quick") is the one flag that
  picks which behavior `_on_search_box_text_changed`/`_on_search_box_key_down`
  drive on each keystroke; `enter_quick_search_mode` (File menu's handler)
  is the only way `_search_mode` becomes `"quick"` - typing on the tree
  always starts (or continues) `"find"`, never `"quick"`, since
  `_start_or_continue_search` sets the mode back to `"find"` defensively
  every time it shows the box from scratch. `_hide_search_box` - already the
  one place both modes' Escape/click-away/navigate-away paths funnel through
  (see type-ahead find above) - is also the one place `_search_mode` resets
  back to `"find"` on the way out, and the one place that clears whichever
  mode was actually active (`FolderTreeCtrl.set_quick_search(None)` vs.
  `clear_search()`).

- **Emptying the box behaves differently per mode, on purpose**: in find
  mode, emptying the query (Backspace to nothing) ends the search entirely,
  same as Escape - there's no such thing as an "empty type-ahead query".
  In quick mode, an empty query is a legitimate, meaningful state (no
  filter - show everything) that the user can keep editing from, so
  `_on_search_box_text_changed` only takes that early-exit path in find
  mode; quick mode always just calls `set_quick_search(text)` regardless of
  whether `text` is empty, and only Escape/clicking elsewhere - never
  emptying the box - actually closes it.

- **Filtering only ever looks at already-loaded, already-*visible* content**
  - the same rule type-ahead find's `_visible_nodes_in_order` already
  follows, and for the same reason: a collapsed or not-yet-expanded folder's
  children haven't been fetched from `FileSystemService`, so there's nothing
  there to search yet, and searching them would mean querying the
  filesystem just to filter, which this app's lazy-load architecture
  deliberately never does outside an explicit user expand. A folder that
  itself doesn't match is still kept (so a matching descendant stays
  reachable in the tree) *only* if it's already loaded, has no load error,
  and is currently expanded (`FolderTreeCtrl._quick_search_keep`, recursive)
  - never force-expanded to reveal a match, and never descending into
  collapsed content to look for one.

- **A quick search never mutates `FileSystemService`'s data or the `_Node`
  cache** - it only changes which already-cached nodes `_rebuild_all` builds
  wx rows for. Like the show-hidden-files setting, there's no cheaper
  incremental update: hiding a row on a `TreeListCtrl` means not creating it
  in the first place (no partial-hide primitive exists), so
  `set_quick_search` always goes through a full `_rebuild_all()` - every
  building call site (`_rebuild_all`'s top level, `_build_node`'s recursive
  children, `_on_children_loaded`'s freshly-fetched children) filters
  through the new `_filtered_sorted` instead of the bare `_sorted` they used
  before this feature existed, a pass-through to `_sorted` whenever no
  quick search is active so nothing changes when the feature isn't in use.

  - **A real bug this caught**: filtering means some nodes' `_build_node`
    call is skipped on a given rebuild pass, but `DeleteAllItems()` had
    already invalidated *every* node's previous `wx_item` - without
    explicitly nulling out the skipped ones too, a filtered-out node would
    keep a dangling reference to a destroyed native item. Confirmed by
    directly asserting a hidden node's `wx_item is None` after filtering
    (see "Verification performed") - `_rebuild_all` now calls
    `_clear_wx_items` (walks the *whole* cached tree, not just the kept
    part) right after `DeleteAllItems()` and before rebuilding, so every
    node starts each rebuild pass with no wx item until `_build_node`
    actually gives it a fresh one.

  - **Every `set_quick_search`/`set_glob_pattern` call restores roughly
    the same scroll position afterward** (`_capture_scroll_anchor`/
    `_restore_scroll_anchor`) - applying a pattern, narrowing or widening
    a live quick-search query, and clearing either filter all go through
    the same `_rebuild_all()`, which always starts drawing from the top
    same as every other `_rebuild_all` call; without this, a row the user
    was looking at could end up scrolled off past the top or bottom of a
    much longer or shorter listing after every single change, which is
    exactly what it looked like from a user's side: "apply/clear resets
    the scroll and sends me to the top." Narrower than
    `apply_rename`/`remove_paths`'s own scroll-preservation (which avoid
    `_rebuild_all()`/`DeleteAllItems()` entirely): a full rebuild is
    unavoidable here (see above), so this only re-establishes the scroll
    position afterward rather than never losing it in the first place.

    - **The selection is the primary anchor, a snapshot of what was
      *visible* is the fallback** - `_restore_scroll_anchor` prefers
      `GetSelections()` (still valid post-rebuild via `_rebuild_all`'s own
      `_reselect`, if the selected row(s) still match) since a real prior
      selection is a far more reliable "what was the user looking at"
      signal than raw position; when nothing was selected at all (e.g.
      applying a pattern from the sidebar without having clicked
      anything), it falls back to `_capture_scroll_anchor`'s
      pre-rebuild snapshot of every then-visible row's path, top-to-
      bottom, and scrolls to whichever of those is still visible now.
      This exists at all because `TreeListCtrl` exposes no way to ask
      "what's at/near the top of the viewport" directly - confirmed by
      hand-testing: `GetScrollPos`/`GetScrollRange` raise a hard
      `wxAssertionError` ("this window is not scrollable") on this
      control, since the underlying native GTK widget's own scrolling
      isn't wired through wx's generic `wx.Window` scrollbar API at all -
      so an ordered list of previously-visible paths is the best
      available substitute, not a pixel-exact one.

- **Highlighting is plain-text bracketing, not color/bold, because this wx
  build's Name column genuinely can't do the latter** - confirmed directly:
  the Name column's renderer is `wx.dataview.DataViewIconTextRenderer`
  (forced by `TreeListCtrl`'s main column, regardless of whether an icon is
  actually set), which has no `EnableMarkup` (unlike the plain
  `DataViewTextRenderer` the other columns use), and `TreeListCtrl` itself
  exposes no per-item font/colour/attr call of any kind - only whole-control
  colors inherited from `wx.Window`. `FolderTreeCtrl._highlighted_name`
  wraps every matched substring of the *displayed* name in `‹›` instead
  (merging overlapping/adjacent matches from different words into one span
  first, so "foo bar" against "foobar.txt" brackets the whole overlap once,
  not as two oddly-nested spans) - `_name_label` applies it after extension-
  stripping, so what's bracketed always matches what's actually on screen.
  Matching itself (`_quick_search_keep`/`_name_matches_quick_search`) is
  always against the real `entry.name`, though, so a word that only matches
  inside a currently-hidden extension still correctly keeps the row even
  though there's nothing left to bracket in what's displayed.

### File actions: Open / Rename / Delete / Properties (`FolderExplorerPage`, `FolderTreeCtrl`)

Four actions apply to whatever's selected in the tree - Open, Rename, and
Properties only make sense for exactly one selected row, Delete works on any
non-empty selection (one or many). All four are reachable from the tree's
right-click context menu and the File menu; Open/Rename/Delete additionally
have their own keyboard shortcuts (Enter/double-click, F2, Delete -
Properties doesn't get one, matching most file managers). Every route
funnels through the same four `FolderExplorerPage` methods
(`open_selected`/`rename_selected`/`delete_selected`/
`show_properties_for_selected`), so each action's actual behavior - and its
"is this legal right now" rule - lives in exactly one place.

- **The tree control only ever reports intent, never decides legality**:
  `FolderTreeCtrl`'s Delete/F2 key handling and its `on_context_menu`
  callback all report "the user asked to do X" (or hand back whatever's
  currently selected); whether X is actually allowed for the current
  selection size is decided by the caller - `FolderExplorerPage`'s own
  methods for the keyboard/context-menu paths, `MainFrame._on_selection_changed`
  for the File menu's enabled state. This mirrors the "Selected: N" callback
  pattern already in this file: a single source of truth instead of the
  tree and the frame each independently tracking "is Rename legal right
  now" and risking disagreement.

- **File menu enabled state**: `MainFrame._build_menu_bar` creates
  `_open_menu_item`/`_rename_menu_item`/`_delete_menu_item`/
  `_properties_menu_item` ("Open\tEnter"/"Rename\tF2"/"Delete\tDel"/
  "Properties..."), all disabled until a selection exists.
  `_on_selection_changed` (already the callback wired from
  `FolderTreeCtrl` -> `FolderExplorerPage._on_tree_selection_changed` for
  "Selected: N") is the one place that also flips these four based on
  `count` - `count == 1` for Open/Rename/Properties, `count >= 1` for
  Delete. The context menu (`FolderExplorerPage._on_tree_context_menu`)
  applies the identical rule to its own "Open"/"Rename"/"Properties" items -
  laid out as Open/Rename, a separator, Delete, a separator, Properties
  (Properties last, its own group, is the usual file-manager convention).

- **Why Enter and the "Open\tEnter" menu accelerator don't double-fire**:
  Enter/double-click activation is unchanged, native
  `EVT_TREELIST_ITEM_ACTIVATED` behavior (see the tree's own docstring) -
  `open_selected` (called from the File menu) just reuses the same
  `_on_activate_entry` that activation already calls, so "Open" behaves
  identically everywhere it can be triggered from. Confirmed by hand-testing
  with `wx.UIActionSimulator` that a real Enter keypress with a row selected
  only ever triggers the native activation path, not the menu's - see
  "Verification performed".

- **Why Delete/F2 don't double-fire against the same-named menu
  accelerators**: `FolderTreeCtrl._on_key_down` handles `WXK_DELETE`/`WXK_F2`
  itself and deliberately does *not* call `event.Skip()` for them (same as
  it already didn't for Space) - an unskipped `EVT_KEY_DOWN` is consumed
  locally and never reaches the frame's menu accelerator table, so despite
  the File menu items carrying the same "\tDel"/"\tF2" accelerator text
  (there purely for on-screen discoverability), only the tree's own handler
  ever actually fires for either key while it has focus. Confirmed by
  hand-testing with `wx.UIActionSimulator` - see "Verification performed".

- **Right-click preserves an existing multi-selection**
  (`FolderTreeCtrl._on_item_context_menu`, bound to
  `EVT_TREELIST_ITEM_CONTEXT_MENU`): right-clicking a row that's already
  part of the current selection leaves the whole selection alone before
  calling `on_context_menu`, so "select three rows, right-click one of
  them" doesn't collapse it down to one, the way a naive
  `UnselectAll()`-then-`Select()` would. Right-clicking a row *outside* the
  current selection replaces it with just that row first - the same
  convention most file managers use. `IsSelected(item)` (not membership-
  testing `GetSelections()`, whose `TreeListItem` results don't support
  `==`/`in` reliably) is what makes this check possible.

- **Rename and Delete never do a full `_rebuild_all()`** - both mutate the
  wx tree surgically instead (`FolderTreeCtrl.apply_rename`/`remove_paths`):
  `apply_rename` calls `SetItemText` on just the renamed row's existing wx
  item, and `remove_paths` calls `DeleteItem` on just the removed row(s)'
  wx items. This is deliberate, not an oversight: `_rebuild_all()` tears
  down every row via `DeleteAllItems()` and re-adds them all, which resets
  the control's vertical scroll position back to the top - jarring if the
  user just deleted or renamed one row out of a long, scrolled-down
  listing. Confirmed by hand-testing (see "Verification performed") that
  neither method ever calls `DeleteAllItems()`, and that unrelated rows'
  underlying wx items survive both operations with the same identity
  (proof no rebuild happened, not just "looks the same").

  - The trade-off: a renamed row doesn't jump to its new alphabetically-sorted
    position right away (it'll land there on the next re-sort or reload)
    the way a full rebuild's `_sorted()` pass would have put it - a much
    smaller cost than losing the user's scroll position on every rename.
  - If the renamed entry is a folder that had already been expanded/loaded,
    `apply_rename` still can't patch its cached children in place (renaming
    a folder changes every descendant's real path too), so it deletes their
    wx rows, drops the cache, and appends a single "Loading…" placeholder -
    the same never-expanded-yet state a folder starts in, so a future
    expand re-queries `FileSystemService` correctly. This is the same
    reset-rather-than-patch trade-off `set_show_hidden` already makes.
  - `remove_paths` also drops each removed node from wherever it lives in
    the cached `_Node` tree (top-level `_roots` or an already-loaded
    parent's `children`) so it can't resurface on some later resort -
    `DeleteItem` on a folder's wx item natively removes its descendant rows
    too, so a removed folder's own cached children don't need separate
    cleanup.

- **`FolderExplorerPage.delete_selected` drops redundant descendants before
  calling `FileSystemService.delete`**: if both a folder and something
  inside it are selected together, deleting the folder already removes the
  descendant, so a separate delete call for it would just fail (it's gone
  by the time its own turn comes) for no reason. `_filter_top_level_selected`
  (sorts shortest-path-first, then keeps a path only if it isn't already
  nested under a path already kept) is what prunes those before the batch
  ever reaches `FileSystemService.delete`.

- **`FileSystemService.delete`/`rename` are batch-tolerant, not
  fail-fast**: `delete(paths)` returns a `DeleteResult` (`deleted`,
  `errors` - path to message) with each path succeeding or failing
  independently, the same "don't abort the whole call over one bad entry"
  spirit as `list_folder`'s `skipped` count - a read-only file in an
  otherwise-deletable multi-selection shouldn't block the rest. `rename`
  raises (`ValueError` for an empty name or one containing a path
  separator, otherwise whatever `os.rename` itself raises) since it's
  always exactly one entry - both exception types are surfaced identically
  by `AsyncTaskRunner`'s `on_error`, no special-casing needed at the call
  site.

- **Delete confirmation is a Settings checkbox** ("Ask for confirmation
  before deleting", `SettingsRepository.get_confirm_delete`/
  `set_confirm_delete`, key `confirm_delete`) - see the Settings section
  below for why it defaults to `True`, the opposite of this app's other
  settings. `delete_selected` only shows the confirmation `wx.MessageBox`
  (wording depends on whether it's one item, named, or several, via
  `_confirm_delete_message`) when `self._confirm_delete` is true; Cancel
  (`wx.NO`) aborts before `FileSystemService.delete` is ever called, the
  same "only act on an explicit OK/Yes" convention `SettingsDialog`/
  `open_folder`'s error `wx.MessageBox` already follow.

### Properties dialog (`app/properties_dialog.py`, File > Properties... / right-click > Properties)

`PropertiesDialog` is a plain `wx.Dialog` with a `CreateButtonSizer(OK)` (no
Cancel - it's read-only, there's nothing to submit), same dialog family as
`SettingsDialog`. `FolderExplorerPage.show_properties_for_selected` (only
meaningful for exactly one selected row, same as Open/Rename) constructs and
`ShowModal()`s it for that entry's path, then `Destroy()`s it - the same
try/finally shape `MainFrame._on_settings` already uses for `SettingsDialog`.

- **Two separate `FileSystemService` methods, not one** -
  `get_properties(path)` (name, extension, full path, permissions
  (`stat.filemode(stat.st_mode)`), and created/modified/accessed dates -
  one `os.stat()` call, always fast) and `calculate_folder_size(path)`
  (walks the whole tree with `os.walk`/`os.lstat`, potentially slow for a
  big folder). Both are still only ever called through `AsyncTaskRunner`
  per this app's blanket rule, but splitting them lets the dialog show the
  fast data immediately while the slow one is still in flight, rather than
  the whole dialog waiting on whichever field is most expensive to compute.
  `get_properties` deliberately leaves a folder's *recursive* size out of
  `FileProperties.size_bytes` (that field holds the folder's own,
  meaningless-to-show directory-entry size in that case) - `PropertiesDialog`
  is the one place that knows to read `size_bytes` only when `is_dir` is
  `False`, and otherwise kick off `calculate_folder_size` separately.

- **"Calculating..." while the recursive size is in flight, without
  freezing the UI**: `_on_properties_loaded` (the fast `get_properties`
  fetch's `on_success`) immediately fills in every other field, and for a
  folder, sets the Size field to "Calculating..." and calls
  `_load_folder_size`, which runs `calculate_folder_size` through its own
  throwaway `AsyncTaskRunner` (same "one throwaway runner per independent
  concurrent fetch" convention as `FolderExplorerPage._on_expand_folder`) -
  `_on_folder_size_loaded` replaces the label once it lands. Confirmed by
  hand-testing (see "Verification performed") that `wx.CallAfter`-delivered
  results still arrive correctly even though the dialog is open via a
  blocking `ShowModal()` - the nested modal event loop still pumps the same
  queued events - and, using an artificially slowed
  `calculate_folder_size`, that a `wx.CallLater` timer kept firing on
  schedule throughout the whole wait, proving the main thread was never
  blocked by the calculation.

- **`calculate_folder_size` uses `os.lstat`, not `os.stat`** - a symlink is
  sized as itself rather than followed, avoiding double-counting (or an
  infinite loop on a symlink cycle) a target that's also reachable via a
  real path elsewhere in the same tree. Like `list_folder`'s `skipped`
  count, a file that can't be stat-ed mid-walk (permission denied, removed
  concurrently) is silently skipped rather than aborting the whole
  calculation - Properties only needs one approximate total, not a report
  of what couldn't be read.

- **Creation date is best-effort, platform-dependent**
  (`file_system_service._created_at`): macOS/BSD's real `st_birthtime` is
  used when present; on Windows, `st_ctime` *is* the creation time; on
  Linux, `st_ctime` means metadata-change time, not creation, and the
  stdlib `stat` interface exposes no reliable creation time there at all -
  rather than mislabel metadata-change time as "Created", this case returns
  `None`, which `formatting.format_timestamp` renders as "-". This is also
  why `format_modified` was renamed `format_timestamp`: it's now shared by
  four different timestamp kinds (a tree row's Modified column, plus
  Properties' Created/Modified/Accessed), not just one.

- **The full-path row has its own copy button** (`⧉`, same glyph and
  clipboard mechanism as the breadcrumb's `_copy_path_btn` - see the
  Clipboard section above) - `PropertiesDialog._on_copy_path` puts the
  dialog's `path` argument on the clipboard, independent of
  `FolderExplorerPage.copy_selected_paths`/`_on_copy_path`, since this
  dialog has no access to (and no need for) the tree's current selection.

### Settings (`app/settings_dialog.py`, File > Settings...)

`SettingsDialog` is a plain `wx.Dialog` with a `CreateButtonSizer(OK|CANCEL)`,
the same shape as `my-redis-viewer`'s `ProfileDialog` - today it holds three
checkboxes ("Show hidden files and folders", "Ask for confirmation before
deleting", "Show file extensions"), but a future setting is just another
control in `_build_ui` plus a field on the OK-captured result, not a new
pattern. `MainFrame._on_settings` only writes through to
`SettingsRepository`/`FolderExplorerPage` when `ShowModal()` returns
`wx.ID_OK` - Cancel discards whatever the user ticked, same as any other
modal form in this app family.

- **`get_confirm_delete`/`get_show_file_extensions` both default to `True`**
  when never set - the opposite convention from `get_show_hidden_files`/
  `get_sidebar_collapsed`, both of which default `False` on no row. Both are
  implemented as `self.get(KEY) != "0"` rather than the usual `== "1"`,
  which is what makes "no row yet" read as `True` instead of `False` -
  asking before an irreversible action, and showing extensions the way
  most file managers do out of the box, are both the safer/more
  conventional defaults. `FolderExplorerPage.set_confirm_delete`/
  `set_show_extensions` just update the relevant flag; neither reloads the
  folder the way `set_show_hidden` does, since neither changes what's
  fetched from `FileSystemService` - see the Extension column bullet above
  for why `set_show_extensions` specifically doesn't even need to.

- **The setting itself lives in `SettingsRepository`**
  (`get_show_hidden_files`/`set_show_hidden_files`, key `show_hidden_files`) -
  no new migration needed, since `settings` is already a generic key/value
  table. Defaults to `False` (hidden files/folders not shown) the same way
  `get_sidebar_collapsed` defaults to `False`: no row yet reads back as the
  falsy string comparison failing.

- **`FileSystemService.list_folder` takes `show_hidden: bool = False`** and
  filters out any entry `_is_hidden()` flags (a leading `.` - the Unix
  convention - or, on Windows, `stat_result.st_file_attributes &
  FILE_ATTRIBUTE_HIDDEN`) before it's even wrapped into a `FileEntry`. A
  filtered-out entry is *not* counted in `FolderListing.skipped`: that field
  means "couldn't be read", and hiding a dotfile on purpose isn't a failure.
  `stat.FILE_ATTRIBUTE_HIDDEN` is checked unconditionally rather than gated on
  `sys.platform`, since the constant exists cross-platform in Python's `stat`
  module even though `st_file_attributes` only actually appears on Windows
  stat results (`getattr(..., 0)` covers everywhere else).

- **`FolderExplorerPage` is the one place that knows the current preference**
  (`self._show_hidden`, seeded from `MainFrame`'s constructor call via
  `show_hidden=settings_repository.get_show_hidden_files()`) and passes it on
  *every* `list_folder` call - both `_load_current_folder`'s top-level load
  and `_on_expand_folder`'s per-row lazy fetch. `set_show_hidden` (called by
  `MainFrame._on_settings` after a successful OK) reloads the currently open
  folder so the new preference takes effect immediately; it's a no-op if the
  value didn't actually change. Reloading resets the tree to its unloaded/
  collapsed state the same as any other top-level reload (`open_folder`,
  `_on_up`, ...) - an acceptable trade-off since changing this setting is a
  deliberate, infrequent action, not a hot path worth preserving expand state
  across.

### Migrations (`app/db/migrations/*.sql`)

Same mechanism as `my-redis-viewer`: add a new numbered `.sql` file (next
sequence number), never edit an already-applied one. `run_migrations()` applies
any file not yet recorded in `schema_migrations`, in filename order, once per
file. `app/db/paths.py` resolves the migrations directory via `sys._MEIPASS`
when frozen so it works both from source and from a PyInstaller build - any new
migration file is automatically picked up by `myfileviewer.spec`'s
`datas=[('app/db/migrations', 'app/db/migrations')]` glob-style entry, no spec
change needed unless the directory itself moves.

### Version (`app/version.py`, `VERSION`)

`app/version.py::get_version()` reads the plain-text `VERSION` file at the
project root (via `app/db/paths.py::project_root()` - the same
frozen-vs-source resolution the migrations dir uses) and is what the
Help > About message box displays (this app has no sidebar About page - see
"No wx.Simplebook / page-switching sidebar" above). It is **not** derived
from git (`git describe` etc.) - a PyInstaller build has no `.git` directory
to read that from at runtime, so `VERSION` is baked in at build time
instead. Anywhere this file needs to be read from, it must also be
**bundled alongside `main.py`/`app/`**: `myfileviewer.spec`'s `datas=[...]`
includes `('VERSION', '.')`. Unlike `my-redis-viewer`, this app has no AUR
package, so there's no PKGBUILD to keep in sync.

See the root `README.md`'s "Versioning" section for how `VERSION` gets
bumped (`scripts/bump-app-version.py`) and how it flows into release tags
and GitHub Actions artifact filenames - this app isn't AUR-packaged, so only
that VERSION/scripts/GitHub-Actions side of the doc applies here, not the
AUR side.

### App icon (`app/app_icon.py`, `app/assets/icons/`)

`myfileviewer.svg` is the source; the PNG sizes, `.ico` and `.icns` next to
it are generated by `.venv/bin/python scripts/generate_icons.py` (needs
`rsvg-convert` + Pillow - dev only) and committed. `MainFrame` sets them as
the window icon via `app_icon_bundle()`. The id
`myfileviewer` must stay consistent everywhere:
- `main.py` sets `sys.argv[0] = APP_ID` before `wx.App()` - GTK derives the
  X11 WM_CLASS / Wayland app_id from argv[0], which would otherwise be
  `main.py` (shared by every app in this monorepo).
- `myfileviewer.spec` bundles `app/assets/icons` and uses the `.ico` (Windows
  executable) and `.icns` (macOS `BUNDLE`).

### PyInstaller packaging gotchas (see my-redis-viewer's/my-data-viewer's git history for the original incident)

- **Always build with this project's own venv's pyinstaller**
  (`.venv/bin/pyinstaller`), never a bare `pyinstaller` resolved from `PATH`.
- **Build via `pyinstaller --noconfirm myfileviewer.spec`**, not
  `pyinstaller ... main.py` - the latter regenerates/overwrites
  `myfileviewer.spec` from scratch, silently wiping the `datas` entry that
  bundles the SQL migrations.
- **The runnable output is `dist/myfileviewer/myfileviewer`.** `build/` is
  PyInstaller's intermediate scratch directory, never a complete runnable tree.

## Verification performed

No committed test suite yet. The full flow (startup restoring the last folder,
opening a folder, sorting each column both directions and confirming
folders-still-sort-first, navigating into/out of a subfolder, adding/removing a
favorite from both the toolbar button and the sidebar's context menu, sidebar
collapse, and settings persistence) was scratch-verified by driving the real
`MainFrame`/`FolderExplorerPage`/`FavoritesSidebar` objects' actual event
handlers in-process against a real `wx.App` (never shown, no mouse automation),
pumping `wx.YieldIfNeeded` so the background thread's `wx.CallAfter` callbacks
actually ran - the same approach `my-disk-viewer`'s own CLAUDE.md documents. This
caught a real bug before it shipped: combining the folders-first group key and
the sort value into one `reverse=True` sort flipped the group order on a
descending click - fixed by splitting it into two stable sorts (see above).

`FolderTreeCtrl`'s lazy-expand rework was verified the same way, driving its
real `_on_item_expanding`/`_on_children_loaded`/`_on_column_sorted` handlers
with hand-constructed fake events (duck-typed objects exposing just
`GetItem()`/`GetColumn()`, matching what a real `wx.dataview.TreeListEvent`
exposes) against a real multi-level temp-folder tree - confirming a folder's
`FileSystemService.list_folder` call happens exactly once, only on its first
expand, that a nested grandchild folder stays unqueried until *it's* expanded,
and that re-expanding or re-sorting never triggers a second query. This is
also what caught both of `SetSortColumn()`'s and native-comparator-sort's
issues documented above - real `EVT_TREELIST_COLUMN_SORTED` header clicks
(checked separately with `wx.UIActionSimulator`, since that particular
question was about a real click's side effects, not about our own handler)
confirmed the collapse-on-sort bug traced back to our own `SetSortColumn()`
call rather than the click itself.

Space-to-expand/collapse and the "Collapse all" button were verified both the
fake-event way (calling `_on_key_down`/`_toggle_selected_expand`/
`collapse_all` directly) and with real input against a shown-but-untouched-by-
mouse `wx.App` window via `wx.UIActionSimulator` - a real Space keypress with
a folder row selected, and a real click on the toolbar button - confirming
both actually reach the same lazy-load path a real arrow click does, and that
collapsing (either way) leaves the `_Node` cache intact rather than forcing a
re-query on the next expand. Enter/double-click activation needed no
verification beyond confirming it was already native - see
`FolderTreeCtrl`'s docstring.

The hidden-files setting was verified end to end against a real temp folder
tree containing both dotfiles and a dotfile-named subfolder: confirmed
`FileSystemService.list_folder` excludes them by default and includes them
with `show_hidden=True`, that `SettingsRepository.get_show_hidden_files`
defaults to `False` and round-trips through `set_show_hidden_files`, that
`FolderExplorerPage.set_show_hidden` reloads the open folder and that
expanding a now-visible hidden folder fetches *its* contents correctly too,
and that the setting is a genuine no-op (`_load_current_folder` doesn't fire
again) when set to its current value. `SettingsDialog` was driven the same
"never shown" way as everything else in this file for its checkbox state,
but its OK/Cancel result plumbing specifically needed a real `ShowModal()`
loop (`wx.CallAfter` to click the button mid-modal) - `EndModal()` asserts if
called without an active `ShowModal()`, so calling `_on_ok` directly the way
other handlers in this file are tested doesn't work for dialogs.

Multi-selection was verified with real input (`wx.UIActionSimulator`) against
a real, shown `wx.App` window - a real Shift+Down twice extended a 1-row
selection to 3, a plain Down afterwards collapsed it back to 1, and
Shift+End/plain Home behaved the same way - confirming Up/Down/PageUp/
PageDown/Home/End with/without Shift all work natively once `TL_MULTIPLE` is
set, no extra code needed. This is also how the "last `Bind()` wins" gotcha
above was found and confirmed: three independent repros (plain lambdas bound
directly to a bare `TreeListCtrl`'s `EVT_TREELIST_SELECTION_CHANGED`, and
even two `wx.Button` `EVT_BUTTON` handlers on the same button) all showed
only the most-recently-bound handler ever firing on a real, subsequent
event - which is what had silently broken `FolderExplorerPage`'s original
`self._list.Bind(EVT_TREELIST_SELECTION_CHANGED, self._update_button_states)`
line: it was clobbering `FolderTreeCtrl`'s own internal binding for the same
event, so the "Selected: N" callback fired exactly once (from
`_rebuild_all`'s direct, non-event call) and never again on a real selection
change. Fixed by removing that second `Bind()` and routing through the
`on_selection_changed` callback parameter instead (see above) - re-verified
with the same real-input test afterwards, confirming both the status bar
text and the button-enabled states it used to drive still update correctly.
Multi-selection surviving a re-sort (`_reselect` preserving every selected
path, not just one) and Space toggling every selected folder independently
were verified the fake-event way, selecting two non-empty folders plus a
file, resorting, and confirming all three stayed selected and both folders
expanded (and fetched their own contents) on a single Space press.

The breadcrumb copy button and paste-a-path navigation were verified against
a real `wx.App` and real temp folders/files, driving `FolderExplorerPage`'s
actual methods (`_on_copy_path`, `try_paste_navigate`,
`_on_breadcrumb_edit_enter`, `_on_breadcrumb_edit_key_down`) with a
hand-constructed `wx.CommandEvent`/`wx.KeyEvent` the same way
`FolderTreeCtrl`'s fake-event tests work: confirmed the copy button round-trips
the open folder's exact path through the real system clipboard; pasting a
file's path swaps the breadcrumb for a focused, prefilled `wx.TextCtrl`
rather than navigating immediately; pressing Enter in it opens the file's
*parent* folder and selects the file itself once the (real, async) listing
lands; pasting a folder's path instead navigates straight there on Enter;
clipboard text that isn't an existing path is silently ignored (breadcrumb
never leaves its normal state); and Escape discards the edit and reverts to
the normal clickable breadcrumb without navigating anywhere. Also confirmed
`open_folder`'s new `select_path` param defaults to clearing
`_pending_select_path` on every other navigation path (Up, a favorite click,
double-clicking a subfolder, ...), so a stale pending selection from an
earlier paste can never resurface on an unrelated later navigation.

Edit > Copy Paths (Ctrl+C) was verified the same way: selecting a mix of
files and a folder in a real temp folder, calling
`FolderExplorerPage.copy_selected_paths()` directly, and confirming the real
clipboard ends up with exactly those rows' absolute paths, one per line,
matching the selection with no extra/missing entries; and that calling it
with nothing selected leaves a pre-existing clipboard value untouched rather
than clobbering it with an empty string.

Open/Rename/Delete were verified against a real `wx.App` and real temp
folders/files, driving both the underlying `FolderExplorerPage` methods
directly and, separately, real keyboard input via `wx.UIActionSimulator`:
renaming a selected file through `rename_selected` (with `wx.TextEntryDialog`
substituted for a fake returning a fixed new name, since a real modal loop
needs the `wx.CallAfter`-driven `ShowModal()` pattern documented above, not a
direct call) actually renamed it on disk and updated the tree row; deleting a
multi-selection of a file and a folder together actually removed both from
disk and from the tree, with `_filter_top_level_selected` confirmed (as a
plain unit test, no wx needed) to drop a path already nested under another
selected path; the confirmation `wx.MessageBox` was confirmed to block the
delete on "No" (file still on disk, still in the tree) and proceed on "Yes",
with `confirm_delete=False` skipping it entirely. Real `wx.UIActionSimulator`
input (not just direct method calls) confirmed a Delete keypress and an F2
keypress each call their respective `FolderExplorerPage` method **exactly
once** despite the File menu carrying the same "\tDel"/"\tF2" accelerator
text - proving `FolderTreeCtrl._on_key_down`'s unskipped `EVT_KEY_DOWN` truly
consumes the keystroke before it reaches the frame's menu accelerator table,
not just "happens to work in this one test." The right-click context menu
was verified with hand-constructed `TreeListEvent`-like objects (same
approach as the tree's other fake-event tests): right-clicking a row already
part of a multi-selection left the whole selection intact, while
right-clicking outside it collapsed the selection to just that row, both
confirmed by inspecting what `on_context_menu` actually received.

The scroll-preservation fix (`apply_rename`/`remove_paths` avoiding
`_rebuild_all()`) was verified by spying on `FolderTreeCtrl.DeleteAllItems`
to confirm it's never called by either method, and - a stronger check than
"the visible scroll looks unchanged" - confirming two unrelated, untouched
rows' `_Node.wx_item` objects retain the exact same identity (`is`, not just
equal) before and after both a delete and a rename elsewhere in a 50-row
listing, proving neither operation tears down and rebuilds the tree at all,
which is what was actually resetting the scroll position back to the top
before this fix.

The command-line target was verified against a real `MainFrame` (with
`app.frame.get_connection` monkeypatched to an in-memory sqlite connection,
so the test never touched the real `~/.my-file-viewer` database) and real
temp folders/files: an absolute folder path opened it directly; an absolute
file path opened its parent folder with the file selected; a relative path
(with the process's cwd temporarily changed to a known directory) resolved
correctly against that cwd; a nonexistent path fell back silently to the
last-folder-or-home logic with no error popup; and passing no path at all
preserved the original startup behavior unchanged.

The Properties dialog was verified against a real `wx.App` and real temp
files/folders, both directly (`FileSystemService.get_properties`/
`calculate_folder_size` called and asserted against known values - a file's
exact size/extension/permissions, a folder's recursive size across a small
multi-file tree) and through the real `PropertiesDialog`: a file's Size
field showed its real size immediately (no "Calculating..." step, since
there's nothing to walk); a folder's Size field read "Calculating..."
immediately after the fast fields populated, then updated to the real
recursive total. Critically, with `calculate_folder_size` monkeypatched to
sleep for 600ms, a real blocking `ShowModal()` call was driven with a
`wx.CallLater`-scheduled poll (the same "schedule a callback, then
`ShowModal()`, then let the callback `EndModal()` it" technique
`SettingsDialog` was already verified with) - confirming the poll's timer
kept firing on its 50ms schedule for the full wait (proving the UI thread
was never blocked by the calculation) and that "Calculating..." was
genuinely observed before the real total replaced it. `show_properties_for_selected`
was confirmed to no-op for zero or multiple selected rows and open the
dialog only for exactly one, matching Open/Rename's own rule; the context
menu's and File menu's "Properties" item enabled state were confirmed to
follow the same `count == 1` rule as Open/Rename. The copy-path button was
confirmed to put the dialog's exact path on the clipboard, same mechanism
as the breadcrumb's own copy button.

The Extension column and "Show file extensions" setting were verified
against a real `wx.App` and a real temp folder with a mix of a multi-dot
name (`archive.tar.gz`), a plain extension, an extensionless file
(`README`), and a folder: confirmed the Extension column reads `.gz` for
the multi-dot file (matching `os.path.splitext`, not a guessed multi-part
extension) and `""` for both the extensionless file and the folder;
sorting by the Extension column both ascending and descending kept folders
first (the existing folders-first-regardless-of-column rule, confirmed
still holding for the new column) and ordered the remaining files
correctly by extension either direction. Confirmed `set_show_extensions(False)`
strips only the extension suffix from each row's Name column (leaving
`entry.name`/`entry.path` and the Extension column itself untouched) and
`set_show_extensions(True)` restores it, both without any
`FileSystemService.list_folder` call happening (a spy on the service
confirmed zero calls across the toggle) - and that `apply_rename` (see the
File actions section) picks a renamed row's new Name-column text through
the same `_name_label` logic, so a rename while extensions are hidden
doesn't leak the new extension back into the Name column. The Settings
checkbox itself was verified the same real-`ShowModal()`-loop way
`SettingsDialog`'s other checkboxes were (a real click posted to the OK
button mid-modal, per the "`EndModal()` needs an active `ShowModal()`"
gotcha already documented above), confirming unchecking it and clicking OK
actually persists `show_file_extensions=False` and updates the open
folder's Name column immediately, live, through `MainFrame._on_settings`.

Moving the "N item(s)" count from the breadcrumb row into its own status
bar field was verified against a real `MainFrame`
(`app.frame.get_connection` monkeypatched to an in-memory sqlite connection,
same isolation as the command-line-target tests above) and a real 165-file
temp folder: confirmed the status bar has exactly 3 fields, reading
"Viewing: <path>" / "165 item(s)" / "Selected: 0" left to right, with
`SetStatusWidths([-1, 220, 120])`; that selecting a row updates field 2
("Selected: N") without touching field 1's item count; and, via
`FolderExplorerPage`'s `on_item_count_changed` callback wired to a plain
list instead of `MainFrame`, that it fires "Open a folder to see its
contents." once at construction (before any folder is open), the real
count once a folder loads, and the reduced count after a delete - the exact
three call sites that used to set `_header_note.SetLabel(...)` directly.

Type-ahead find was verified against a real `wx.App` and real temp folders,
combining hand-constructed events fed directly to the real handlers
(`_on_char`, `_on_search_box_text_changed`, `_on_search_box_key_down`,
`_on_search_box_kill_focus` - mirroring `FolderTreeCtrl`'s other fake-event
tests, and deterministic regardless of the environment's window manager)
with real keyboard/mouse input via `wx.UIActionSimulator` where that
mattered specifically. Confirmed via direct calls: typing "f" starts a
search and jumps to the first match; setting the box's text further (the
same effect as native typing) narrows the match correctly and
case-insensitively; Down/Up cycle forward/backward through matches
(wrapping around); Escape moves focus to the tree, which - via
`EVT_KILL_FOCUS` - hides the box, clears its text, and clears
`FolderTreeCtrl`'s cycling state; a plain kill-focus event alone (standing
in for "the user clicked a different focusable widget") does the same;
`open_folder`'s defensive `_hide_search_box()` call correctly closes an
active search that was never given a chance to lose focus first (the
breadcrumb-segment-click gap); a match inside a *collapsed* subfolder is
not found until it's expanded, with no extra `FileSystemService` call once
expanded (it was already loaded).

Real `wx.UIActionSimulator` input confirmed the box genuinely takes OS-level
keyboard focus with a visible cursor after the first character, that a real
Down keypress cycles matches and a real Escape hides the box and returns
focus to the tree, that a real Space keypress still toggles a folder's
expand state normally when no search is active, and - holding Shift for one
letter - that the box displays real, actually-typed mixed case (`"Report"`)
rather than `EVT_KEY_DOWN`'s uppercase-normalized form, confirming
`_on_char`'s deliberate use of `EVT_CHAR`. This same real-input testing is
also what caught the `wx.CallAfter` race documented above (a fast-enough
next keystroke occasionally still landing on the tree before the deferred
focus shift completed, losing characters until `_start_or_continue_search`
was made to accumulate instead of unconditionally overwrite) - repeated
runs (8+ in a row) confirmed a full word types into the box correctly and
reliably after that fix. Note for future work in this sandboxed environment
specifically: it has no real window manager (`wx.Frame.FindFocus()` returns
`None` even after `Show()`/`Raise()`/`SetFocus()`), which makes
`wx.UIActionSimulator` tests that depend on real OS-level focus transfer
between two different widgets inherently flaky here regardless of
correctness - prefer direct calls to the real event handlers for
deterministic verification of this kind of feature, and treat
`UIActionSimulator` runs as corroborating evidence over several repeated
runs, not as a single pass/fail check.

The right sidebar was verified against a real `MainFrame`
(`app.frame.get_connection` monkeypatched to a single shared in-memory
sqlite connection - reused across two separate `MainFrame` instances
specifically to prove persistence, not just in-session state): confirmed
`get_right_sidebar_collapsed` defaults to `False`; clicking the toggle
collapses it (`GetMinSize()` shrinking from `EXPANDED_WIDTH` to
`COLLAPSED_WIDTH`) and persists that immediately; toggling the right
sidebar leaves the left sidebar's own collapsed state completely
unaffected; and a second `MainFrame` built against that same underlying
connection restores the collapsed state on startup, same as the left
sidebar already does.

The glob pattern filter's matching rules (`app/glob_match.py`) were
verified as plain unit tests, no wx needed: `full_match` against
`src/**/*.py` correctly matches a `.py` file directly inside `src` *and*
one several folders deeper (`**` consuming zero segments as well as
several), and correctly rejects both `docs/readme.py` (wrong leading
literal segment) and `src` itself (the pattern requires something *after*
`src/`); `node_modules/**/*` matches everything directly inside
`node_modules` as well as deeper, but not `node_modules` itself; a
bare, unslashed `*foo*`/`*.py` matches at any depth via the implicit
leading `**/`. `could_match_descendant` was verified separately:
`True` for `src` and `src/utils` against `src/**/*.py` (both legitimate,
still-extendable prefixes), `False` for `docs` (a dead end - the pattern's
first literal segment can never be satisfied), `True` for `node_modules`
against `node_modules/**/*`.

End to end, against a real `wx.App`, real temp folders, and a real
`FolderExplorerPage`/`FolderTreeCtrl`/`RightSidebar`: applying
`src/**/*.py` left only `src` visible at the top level of a tree also
containing `node_modules` and `docs`; expanding `src` (via a direct
`_on_children_loaded` call, the real lazy-expand path) showed only its
`.py` file and its `utils` subfolder (kept as a navigable ancestor,
`notes.txt` excluded), and expanding `utils` in turn showed only its own
matching file - confirming a pattern is only ever calculated for a
subfolder once it's actually expanded, never eagerly. Applying
`node_modules/**/*` similarly left only `node_modules` visible at the top
level, with everything directly inside it (files and folders alike)
shown once expanded. Applying a bare `*foo*` confirmed the necessary
trade-off documented above: every top-level folder stayed visible as an
unconfirmed placeholder (there being no way to rule any of them out
without looking inside, which the lazy-expand requirement forbids doing
eagerly), while the one non-matching top-level *file* was correctly
excluded outright. Clearing the pattern (`None`) restored every row.
Both filters active together was verified directly against `_is_kept`:
a file matching quick search's word but not the glob pattern (or vice
versa) was confirmed excluded (a true AND for leaf results), while the
folder leading to the one file matching *both* stayed visible and
expandable purely off the glob pattern's own reachability proof, even
before quick search had anything loaded to confirm on its own -
confirming the asymmetric-composition design decision documented above,
and that it didn't silently make an intended-reachable folder
unreachable the way requiring loaded proof from *both* filters would
have (the actual bug this test caught and the redesign fixed).

Through the real `MainFrame`/`RightSidebar` widgets specifically (same
shared-in-memory-connection, two-`MainFrame`-instances technique as the
collapse-state verification above): typing a pattern into
`RightSidebar._pattern_input` and firing a real `EVT_TEXT_ENTER` (Enter)
applied it and updated the visible tree; the Clear button emptied the box
and cleared the filter in one step; `MainFrame.settings_repository`
correctly persisted the applied pattern (and `None` after Clear); and a
second, freshly-constructed `MainFrame` against that same connection
restored the pattern into *both* `FolderExplorerPage`'s active filter
*and* `RightSidebar`'s own input box, matching what was left applied
before - confirming the "persists across navigation and restarts"
behavior chosen for this feature (as opposed to quick search's
transient-session one).

Quick search was verified against a real `wx.App` and real temp folders,
combining direct calls to `FolderTreeCtrl.set_quick_search`/
`_visible_nodes_in_order` (a multi-level tree with one subfolder pre-expanded,
so its contents count as "visible") with direct calls to
`FolderExplorerPage.enter_quick_search_mode`/`_on_search_box_text_changed`/
`_on_search_box_key_down`/`_on_search_box_kill_focus` - the latter standing in
for real focus transfer for the same documented reason type-ahead find's own
tests do (no window manager in this sandbox, see below). Confirmed: a
single-word filter hides every non-matching row while keeping a non-matching
but expanded folder that has a matching child (and hides an expanded folder
whose children *don't* match); a matched name's Name column reads with the
matched substring wrapped in `‹›`; a multi-word filter keeps a row matching
*any* word, not all; clearing the filter (empty query, and `None`) restores
every row; and, directly asserting on the `_Node` objects themselves (not
just what's on screen), that a filtered-out node's `wx_item` is `None` after
the rebuild rather than a dangling reference to a deleted native item -
confirming the `_clear_wx_items` fix. Through `FolderExplorerPage`: confirmed
`enter_quick_search_mode` (the File > Quick Search / Ctrl+P handler) shows
the box in `"quick"` mode; typing into it live-filters the tree; Escape
(driving `_on_search_box_key_down` then the kill-focus handler directly)
clears the filter, hides the box, and resets `_search_mode` back to `"find"`;
and that type-ahead find still works correctly afterward, starting a fresh
`"find"`-mode session unaffected by the quick search that ran before it -
proving the two modes sharing one box don't leak state into each other.

Ctrl+P being handled directly in `FolderTreeCtrl._on_key_down` (rather than
relying solely on the File menu's `"\tCtrl+P"` accelerator) was verified by
reproducing the reported bug's exact scenario directly: selecting a row (so
the tree itself, not the search box, holds keyboard focus and a selection)
and dispatching a hand-constructed Ctrl+P `wx.KeyEvent` straight to
`_on_key_down` - confirming it opens quick search every time this way, where
the File-menu-accelerator-only path was unreliable in that same scenario.
The menu path (`MainFrame._on_quick_search`) was re-confirmed unaffected
alongside it.

The scroll-restoration fix was verified against a real `wx.App` and a real
203-file temp folder (200 unrelated files plus 3 matches spread across the
alphabetical order, so the full listing's scroll position is meaningful),
spying on `FolderTreeCtrl.EnsureVisible` itself rather than trying to query
on-screen visibility directly (`TreeListCtrl` exposes no per-item "is this
actually visible" call, and its generic `wx.Window` scrollbar API - see
above - is unusable on this control). Confirmed with a row selected: pressing
Escape with a filtered row selected calls `EnsureVisible` for that row once
the filter clears and the full listing is rebuilt; and selecting a row while
filtered, then triggering the same kill-focus path a real click on that row
takes (stealing focus from the search box), leaves that row both selected
*and* the target of an `EnsureVisible` call - not just scrolled to the top
of the now much-longer unfiltered listing. Confirmed the fallback with
*nothing* selected at all (`UnselectAll()` before applying/clearing): both
`set_glob_pattern("*.py")` and clearing it back to `None` call `EnsureVisible`
for one of the rows that was already visible immediately beforehand, rather
than always landing on the very first row of whatever's now displayed - and
that a real prior selection still takes priority over that fallback whenever
one exists. This behavior was also confirmed to now apply on *every* such
call, not only the one that clears a filter back to nothing (the gap the
original, narrower fix left behind) - `set_glob_pattern`/`set_quick_search`
both restore an anchor on every call that actually changes something.

## What's next (not built yet)

- The right sidebar (`RightSidebar`) now has its first real section
  (Patterns, see below) - future features keep going in the same way, one
  section at a time.
- A file-type column (mentioned in the initial spec as a planned future
  column) - the glob-based selection half of that same original ask is now
  built (see the Glob pattern filter section below).
- Recursive folder size is now available on demand (Properties dialog), but
  the folder contents tree's own Size column still always reads "-" for a
  folder - showing it there for every visible folder row would mean an
  async recursive walk per row, not just per Properties click, so it's left
  as a possible future column rather than done as a side effect of this
  feature.
- Packaging beyond the PyInstaller `.spec`/GitHub Actions build - no AUR
  `PKGBUILD` and no `docs/my-file-viewer/` GitHub Pages homepage yet, unlike the
  sibling apps (neither was part of the initial spec for this project).
