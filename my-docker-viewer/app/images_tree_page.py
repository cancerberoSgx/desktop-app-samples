from datetime import datetime
from typing import Dict, List, Optional, Set

import wx
import wx.dataview as dv

from .async_task import AsyncTaskRunner
from .formatting import format_bytes
from .image_details_dialog import show_image_details
from .models import ImageNode
from .repositories import ImageRepository

# (header label, initial width) per tree column.
_COLUMNS = [
    ("Image", 300),
    ("Image ID", 110),
    ("Size", 90),
    ("Adds", 90),
    ("Layers", 60),
    ("Containers", 85),
    ("Descendants", 90),
    ("Created", 130),
    ("Notes", 260),
]
_COL_IMAGE, _COL_ID, _COL_SIZE, _COL_ADDS, _COL_LAYERS, _COL_CONTAINERS, _COL_DESCENDANTS, _COL_CREATED, _COL_NOTES = range(
    len(_COLUMNS)
)


def _added_bytes(node: ImageNode, parent: Optional[ImageNode]) -> Optional[int]:
    """What this image adds on top of its parent - `None` for a root,
    which has no parent to be measured against."""
    if parent is None:
        return None
    return max(node.size_bytes - parent.size_bytes, 0)


def _format_created(created: str) -> str:
    """Docker's RFC 3339 timestamp (nanosecond precision, `Z` or offset)
    trimmed to a readable local-ish `YYYY-MM-DD HH:MM`; returned as-is if
    it doesn't parse."""
    try:
        return datetime.fromisoformat(created[:19]).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return created


class _NodeComparator(dv.TreeListItemComparator):
    """Sorts siblings when a column header is clicked - by the node's
    underlying value (bytes, counts, timestamps), not its display text, so
    "9.0 MB" doesn't sort above "10.0 MB"."""

    def __init__(self, page: "ImagesTreePage") -> None:
        super().__init__()
        self._page = page

    def Compare(self, treelist, column, first, second) -> int:
        a = self._page._sort_value(first, column)
        b = self._page._sort_value(second, column)
        return (a > b) - (a < b)


class ImagesTreePage(wx.Panel):
    """Read-only view of every local image arranged as a parent/child tree:
    which images were built on top of which. Docker doesn't report this
    itself - the links are inferred by `ImageRepository.lineage()` from
    shared layer prefixes (see `link_image_parents` for the reasoning and
    its inherent limits, which the hint line on this page also states so a
    "missing" link doesn't read as a bug).

    Loads on every visit (`on_shown`) rather than at construction or on a
    timer: it's one `docker image ls` plus one bulk `docker image inspect`
    - cheap - and the tree is derived from the image list, which the Images
    screen (or a build elsewhere) may have changed since the last visit.

    No actions beyond Info here on purpose - removing/pruning stays on the
    Images screen, which already owns that (including the cascade dialog);
    Info opens the same `ImageDetailsDialog` that screen uses."""

    def __init__(self, parent: wx.Window, repository: ImageRepository) -> None:
        super().__init__(parent)
        self._repository = repository
        self._roots: List[ImageNode] = []
        self._parents: Dict[str, ImageNode] = {}
        # Which nodes are expanded, by image ID, so a reload/filter change
        # keeps what the user opened/closed. None until the first real
        # render, which expands everything.
        self._expanded_ids: Optional[Set[str]] = None
        # A filtered render force-expands every match, so it must not be
        # read back as the user's own expansion state.
        self._last_render_filtered = False
        self._async = AsyncTaskRunner(self)

        outer = wx.BoxSizer(wx.VERTICAL)

        self._error_text = wx.StaticText(self, label="")
        self._error_text.SetForegroundColour(wx.Colour(180, 30, 30))
        outer.Add(self._error_text, 0, wx.LEFT | wx.RIGHT | wx.TOP, 12)
        self._error_text.Hide()

        # Row 1: actions.
        actions_bar = wx.BoxSizer(wx.HORIZONTAL)
        self._refresh_btn = wx.Button(self, label="Refresh")
        self._info_btn = wx.Button(self, label="Info")
        self._expand_btn = wx.Button(self, label="Expand all")
        self._collapse_btn = wx.Button(self, label="Collapse all")
        for btn in (self._refresh_btn, self._info_btn, self._expand_btn):
            actions_bar.Add(btn, 0, wx.RIGHT, 8)
        actions_bar.Add(self._collapse_btn, 0)
        actions_bar.AddStretchSpacer()
        self._summary_text = wx.StaticText(self, label="")
        self._summary_text.SetForegroundColour(wx.Colour(120, 120, 120))
        actions_bar.Add(self._summary_text, 0, wx.ALIGN_CENTER_VERTICAL)
        outer.Add(actions_bar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)

        # Row 2: filters.
        filters_bar = wx.BoxSizer(wx.HORIZONTAL)
        filters_bar.Add(wx.StaticText(self, label="Name:"), 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 4)
        self._name_filter = wx.SearchCtrl(self, size=(200, -1))
        self._name_filter.ShowCancelButton(True)
        filters_bar.Add(self._name_filter, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        self._hide_standalone = wx.CheckBox(self, label="Hide standalone images (no local parent or children)")
        filters_bar.Add(self._hide_standalone, 0, wx.ALIGN_CENTER_VERTICAL)
        outer.Add(filters_bar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 12)

        hint = wx.StaticText(
            self,
            label=(
                "Parent/child links are inferred from shared image layers - docker doesn't report them. "
                "A parent only appears if that exact version is still present locally."
            ),
        )
        hint.SetForegroundColour(wx.Colour(120, 120, 120))
        outer.Add(hint, 0, wx.LEFT | wx.RIGHT | wx.TOP | wx.BOTTOM, 12)

        self._tree = dv.TreeListCtrl(self, style=dv.TL_SINGLE | wx.BORDER_SUNKEN)
        for label, width in _COLUMNS:
            self._tree.AppendColumn(label, width=width, flags=wx.COL_RESIZABLE | wx.COL_SORTABLE)
        self._comparator = _NodeComparator(self)  # must outlive the tree's use of it
        self._tree.SetItemComparator(self._comparator)
        outer.Add(self._tree, 1, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)

        self.SetSizer(outer)

        self._refresh_btn.Bind(wx.EVT_BUTTON, lambda evt: self.reload())
        self._info_btn.Bind(wx.EVT_BUTTON, self._on_info)
        self._expand_btn.Bind(wx.EVT_BUTTON, lambda evt: self._set_all_expanded(True))
        self._collapse_btn.Bind(wx.EVT_BUTTON, lambda evt: self._set_all_expanded(False))
        self._name_filter.Bind(wx.EVT_TEXT, lambda evt: self._populate_tree())
        self._name_filter.Bind(wx.EVT_SEARCHCTRL_CANCEL_BTN, self._on_name_filter_cancel)
        self._hide_standalone.Bind(wx.EVT_CHECKBOX, lambda evt: self._populate_tree())
        self._tree.Bind(dv.EVT_TREELIST_SELECTION_CHANGED, lambda evt: self._update_button_states())
        self._tree.Bind(dv.EVT_TREELIST_ITEM_ACTIVATED, self._on_info)

        self._update_button_states()

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------
    def on_shown(self) -> None:
        """Called by MainFrame each time the user navigates here - see the
        class docstring for why this reloads every visit."""
        self.reload()

    def reload(self) -> None:
        if self._async.is_busy():
            return
        self._summary_text.SetLabel("Loading...")
        if not self._roots:
            self._tree.DeleteAllItems()
            self._tree.AppendItem(self._tree.GetRootItem(), "Loading images...")
        self.Layout()
        self._async.run(
            work=self._repository.lineage,
            on_success=self._on_loaded,
            on_error=self._on_load_error,
            disable=[self._refresh_btn],
        )

    def _on_loaded(self, roots: List[ImageNode]) -> None:
        self._set_error(None)
        self._roots = sorted(roots, key=lambda n: n.label.lower())
        self._parents = {}
        for root in self._roots:
            self._index_parents(root)
        self._populate_tree()

    def _on_load_error(self, exc: Exception) -> None:
        self._set_error(str(exc))
        self._roots = []
        self._parents = {}
        self._populate_tree()

    def _index_parents(self, node: ImageNode) -> None:
        node.children.sort(key=lambda n: n.label.lower())
        for child in node.children:
            self._parents[child.id] = node
            self._index_parents(child)

    def _set_error(self, message: Optional[str]) -> None:
        if message:
            self._error_text.SetLabel(message)
            self._error_text.Show()
        else:
            self._error_text.Hide()
        self.Layout()

    # ------------------------------------------------------------------
    # Filtering / rendering
    # ------------------------------------------------------------------
    def _matches(self, node: ImageNode, needle: str) -> bool:
        if not needle:
            return True
        haystack = [node.id, node.label, *node.repo_tags]
        return any(needle in text.lower() for text in haystack)

    def _visible_subtree(self, node: ImageNode, needle: str) -> bool:
        """True if this node or any descendant matches the name filter -
        an ancestor of a match stays visible so the match keeps its place
        in the tree rather than being shown out of context."""
        return self._matches(node, needle) or any(self._visible_subtree(c, needle) for c in node.children)

    def _populate_tree(self) -> None:
        selected = self._selected_node()
        selected_id = selected.id if selected else None
        needle = self._name_filter.GetValue().strip().lower()
        hide_standalone = self._hide_standalone.GetValue()

        if self._expanded_ids is not None and not self._last_render_filtered:
            current = self._current_expanded_ids()
            if current is not None:
                self._expanded_ids = current
        self._last_render_filtered = bool(needle)

        self._tree.DeleteAllItems()
        root_item = self._tree.GetRootItem()
        to_select = None

        def add(parent_item, node: ImageNode) -> None:
            nonlocal to_select
            item = self._tree.AppendItem(parent_item, node.label, data=node)
            self._render_row(item, node)
            if node.id == selected_id:
                to_select = item
            for child in node.children:
                if self._visible_subtree(child, needle):
                    add(item, child)
            # A filter always expands, so every match is actually visible.
            if needle or self._expanded_ids is None or node.id in self._expanded_ids:
                self._tree.Expand(item)

        shown_roots = 0
        for root in self._roots:
            if hide_standalone and not root.children:
                continue
            if not self._visible_subtree(root, needle):
                continue
            add(root_item, root)
            shown_roots += 1

        if self._expanded_ids is None and self._roots:
            self._expanded_ids = self._current_expanded_ids() or set()

        if to_select is not None:
            self._tree.Select(to_select)
            self._tree.EnsureVisible(to_select)

        total = len(self._parents) + len(self._roots)
        linked = len(self._parents)
        self._summary_text.SetLabel(
            f"{total} images, {linked} with a local parent, {sum(1 for r in self._roots if r.children)} base images"
            if self._roots
            else ""
        )
        self.Layout()
        self._update_button_states()

    def _render_row(self, item: dv.TreeListItem, node: ImageNode) -> None:
        parent = self._parents.get(node.id)
        added = _added_bytes(node, parent)
        self._tree.SetItemText(item, _COL_ID, node.id)
        self._tree.SetItemText(item, _COL_SIZE, format_bytes(node.size_bytes))
        self._tree.SetItemText(item, _COL_ADDS, "-" if added is None else f"+{format_bytes(added)}")
        self._tree.SetItemText(item, _COL_LAYERS, str(node.layer_count))
        self._tree.SetItemText(item, _COL_CONTAINERS, str(node.containers))
        self._tree.SetItemText(item, _COL_DESCENDANTS, str(node.descendant_count()))
        self._tree.SetItemText(item, _COL_CREATED, _format_created(node.created))
        notes = []
        if len(node.repo_tags) > 1:
            notes.append("Also tagged: " + ", ".join(node.repo_tags[1:]))
        if node.same_layers_as:
            notes.append("Same layers as: " + ", ".join(node.same_layers_as))
        self._tree.SetItemText(item, _COL_NOTES, "; ".join(notes))

    def _sort_value(self, item: dv.TreeListItem, column: int):
        node: Optional[ImageNode] = self._tree.GetItemData(item)
        if node is None:
            return ""
        if column == _COL_ID:
            return node.id
        if column == _COL_SIZE:
            return node.size_bytes
        if column == _COL_ADDS:
            added = _added_bytes(node, self._parents.get(node.id))
            return -1 if added is None else added
        if column == _COL_LAYERS:
            return node.layer_count
        if column == _COL_CONTAINERS:
            return node.containers
        if column == _COL_DESCENDANTS:
            return node.descendant_count()
        if column == _COL_CREATED:
            return node.created
        if column == _COL_NOTES:
            return self._tree.GetItemText(item, _COL_NOTES).lower()
        return node.label.lower()

    def _iter_items(self):
        item = self._tree.GetFirstItem()
        while item.IsOk():
            yield item
            item = self._tree.GetNextItem(item)

    def _current_expanded_ids(self) -> Optional[Set[str]]:
        """Expanded node IDs as currently shown, or None if the tree holds
        no image rows at all (empty, the loading placeholder, an error) -
        nothing to learn from, so the caller keeps what it had."""
        expanded = set()
        saw_node = False
        for item in self._iter_items():
            node = self._tree.GetItemData(item)
            if node is None:
                continue
            saw_node = True
            if self._tree.IsExpanded(item):
                expanded.add(node.id)
        return expanded if saw_node else None

    def _set_all_expanded(self, expanded: bool) -> None:
        for item in list(self._iter_items()):
            if expanded:
                self._tree.Expand(item)
            else:
                self._tree.Collapse(item)

    def _selected_node(self) -> Optional[ImageNode]:
        item = self._tree.GetSelection()
        if not item.IsOk():
            return None
        return self._tree.GetItemData(item)

    def _update_button_states(self) -> None:
        self._info_btn.Enable(self._selected_node() is not None)
        has_rows = bool(self._roots)
        self._expand_btn.Enable(has_rows)
        self._collapse_btn.Enable(has_rows)

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------
    def _on_name_filter_cancel(self, event: wx.CommandEvent) -> None:
        self._name_filter.SetValue("")
        self._populate_tree()

    def _on_info(self, event: wx.Event) -> None:
        node = self._selected_node()
        if node is None:
            return
        show_image_details(self, node.reference, self._repository)
