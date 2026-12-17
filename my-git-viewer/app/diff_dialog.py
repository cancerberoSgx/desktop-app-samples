from typing import List, Optional, Sequence

import wx
import wx.stc as stc

from . import git_service
from .async_task import LatestLoad
from .file_diff import ADDED, CONTEXT, HUNK, REMOVED, DiffLine, FileDiff
from .models import Commit, FileChange
from .repositories import SettingsRepository
from .syntax import apply_syntax

_MARKER_REMOVED, _MARKER_ADDED, _MARKER_HUNK, _MARKER_FILLER = range(4)
_MARKERS = {REMOVED: _MARKER_REMOVED, ADDED: _MARKER_ADDED, HUNK: _MARKER_HUNK}
_INDICATOR_REMOVED, _INDICATOR_ADDED = stc.STC_INDIC_CONTAINER, stc.STC_INDIC_CONTAINER + 1

_LIGHT = {
    "text": "#1f2328", "background": "#ffffff", "number": "#6e7781", "margin": "#f6f8fa",
    _MARKER_REMOVED: "#ffebe9", _MARKER_ADDED: "#e2fbe8", _MARKER_HUNK: "#ddf0ff", _MARKER_FILLER: "#eff1f3",
    _INDICATOR_REMOVED: "#ff5c50", _INDICATOR_ADDED: "#2fbf57",
}
_DARK = {
    "text": "#e6edf3", "background": "#0f131a", "number": "#8b949e", "margin": "#161b22",
    _MARKER_REMOVED: "#3c1a1e", _MARKER_ADDED: "#12301e", _MARKER_HUNK: "#152a45", _MARKER_FILLER: "#1a1f27",
    _INDICATOR_REMOVED: "#f85149", _INDICATOR_ADDED: "#2ea043",
}


class DiffPane(stc.StyledTextCtrl):
    """Read-only code with line numbers and changes marked. Shows one side
    of a side-by-side diff, or a whole unified one."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent, style=wx.BORDER_SUNKEN)
        self._dark = wx.SystemSettings.GetAppearance().IsDark()
        colors = _DARK if self._dark else _LIGHT
        self._colors = colors
        font = wx.Font(wx.FontInfo(10).Family(wx.FONTFAMILY_TELETYPE))
        self.StyleSetFont(stc.STC_STYLE_DEFAULT, font)
        self.StyleSetForeground(stc.STC_STYLE_DEFAULT, wx.Colour(colors["text"]))
        self.StyleSetBackground(stc.STC_STYLE_DEFAULT, wx.Colour(colors["background"]))
        for marker in (_MARKER_REMOVED, _MARKER_ADDED, _MARKER_HUNK, _MARKER_FILLER):
            self.MarkerDefine(marker, stc.STC_MARK_BACKGROUND, background=wx.Colour(colors[marker]))
        for indicator in (_INDICATOR_REMOVED, _INDICATOR_ADDED):
            self.IndicatorSetStyle(indicator, stc.STC_INDIC_STRAIGHTBOX)
            self.IndicatorSetForeground(indicator, wx.Colour(colors[indicator]))
            self.IndicatorSetAlpha(indicator, 110)
            self.IndicatorSetOutlineAlpha(indicator, 110)
            self.IndicatorSetUnder(indicator, True)
        for margin in range(5):
            self.SetMarginWidth(margin, 0)
            self.SetMarginMask(margin, 0)
        self.SetMarginType(0, stc.STC_MARGIN_TEXT)
        self.SetMarginLeft(6)
        self.SetTabWidth(4)
        self.SetCaretWidth(0)
        self.SetEOLMode(stc.STC_EOL_LF)
        self.SetUndoCollection(False)
        self.SetReadOnly(True)

    def show_lines(self, lines: Sequence[Optional[DiffLine]], path: str, margins: Sequence[str]) -> None:
        """Show `lines` (None is an empty filler), with `margins` beside them."""
        self.SetReadOnly(False)
        self.ClearAll()
        self.MarkerDeleteAll(-1)
        self.MarginTextClearAll()
        apply_syntax(self, path, self._dark)
        self.StyleSetForeground(stc.STC_STYLE_LINENUMBER, wx.Colour(self._colors["number"]))
        self.StyleSetBackground(stc.STC_STYLE_LINENUMBER, wx.Colour(self._colors["margin"]))
        self.SetText("\n".join(line.text if line else "" for line in lines))
        for number, (line, margin) in enumerate(zip(lines, margins)):
            self.MarginSetText(number, margin)
            self.MarginSetStyle(number, stc.STC_STYLE_LINENUMBER)
            marker = _MARKERS.get(line.kind) if line else _MARKER_FILLER
            if marker is not None:
                self.MarkerAdd(number, marker)
            if line and line.changed_ranges:
                self.SetIndicatorCurrent(_INDICATOR_REMOVED if line.kind == REMOVED else _INDICATOR_ADDED)
                for start, end in line.changed_ranges:
                    # The editor counts positions in UTF-8 bytes.
                    offset = len(line.text[:start].encode())
                    length = len(line.text[start:end].encode())
                    self.IndicatorFillRange(self.PositionFromLine(number) + offset, length)
        self.SetReadOnly(True)
        widest = max(margins, key=len, default="")
        self.SetMarginWidth(0, self.TextWidth(stc.STC_STYLE_LINENUMBER, f"{widest} ") if widest else 0)
        # Otherwise it keeps the width of the widest file shown so far.
        self.SetScrollWidth(1)
        self.SetScrollWidthTracking(True)
        self.SetXOffset(0)


class FileDiffDialog(wx.Dialog):
    """Changes a commit made to a file, with buttons to go through the
    commit's other files."""

    def __init__(
        self,
        parent: wx.Window,
        settings_repository: SettingsRepository,
        repository_path: str,
        commit: Commit,
        files: List[FileChange],
        index: int,
    ) -> None:
        super().__init__(
            parent,
            title=f"{commit.short_hash} {commit.subject}",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.MAXIMIZE_BOX,
        )
        self._settings = settings_repository
        self._repository_path = repository_path
        self._commit = commit
        self._files = files
        self.index = index
        self._diff = FileDiff([], [])
        self._load = LatestLoad(self)

        self._path = wx.StaticText(self, style=wx.ST_ELLIPSIZE_START)
        self._path.SetFont(self._path.GetFont().Bold())
        self._summary = wx.StaticText(self)
        self._side_by_side = wx.RadioButton(self, label="Side by side", style=wx.RB_GROUP)
        unified = wx.RadioButton(self, label="Unified")
        (self._side_by_side if settings_repository.get_diff_side_by_side() else unified).SetValue(True)
        self._whole_file = wx.CheckBox(self, label="Show whole file")
        self._note = wx.StaticText(self)
        self._position = wx.StaticText(self)
        self._previous_btn = wx.Button(self, label="← Previous file")
        self._previous_btn.SetToolTip("Alt+Up")
        self._next_btn = wx.Button(self, label="Next file →")
        self._next_btn.SetToolTip("Alt+Down")

        self._splitter = wx.SplitterWindow(self, style=wx.SP_LIVE_UPDATE)
        self._splitter.SetMinimumPaneSize(150)
        self._splitter.SetSashGravity(0.5)
        self._left = DiffPane(self._splitter)
        self._right = DiffPane(self._splitter)
        self._left.SetUseVerticalScrollBar(False)  # The right one scrolls both.
        self._left.Hide()
        self._splitter.Initialize(self._right)

        title = wx.BoxSizer(wx.HORIZONTAL)
        title.Add(self._path, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        title.Add(self._summary, 0, wx.ALIGN_CENTER_VERTICAL)
        toolbar = wx.BoxSizer(wx.HORIZONTAL)
        toolbar.Add(self._side_by_side, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 8)
        toolbar.Add(unified, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 20)
        toolbar.Add(self._whole_file, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 20)
        toolbar.Add(self._note, 0, wx.ALIGN_CENTER_VERTICAL)
        toolbar.AddStretchSpacer()
        toolbar.Add(self._position, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 12)
        toolbar.Add(self._previous_btn, 0, wx.RIGHT, 4)
        toolbar.Add(self._next_btn)
        self._toolbar = toolbar
        close_btn = wx.Button(self, wx.ID_CANCEL, "Close")  # Also makes Esc close it.

        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(title, 0, wx.EXPAND | wx.ALL, 12)
        outer.Add(toolbar, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        outer.Add(self._splitter, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 12)
        outer.Add(close_btn, 0, wx.ALIGN_RIGHT | wx.ALL, 12)
        self.SetSizer(outer)
        width, height = wx.GetTopLevelParent(parent).GetSize()
        self.SetSize(max(900, int(width * 0.95)), max(560, int(height * 0.95)))
        self.CentreOnParent()

        self._side_by_side.Bind(wx.EVT_RADIOBUTTON, self._on_layout)
        unified.Bind(wx.EVT_RADIOBUTTON, self._on_layout)
        self._whole_file.Bind(wx.EVT_CHECKBOX, lambda event: self._load_diff())
        self._previous_btn.Bind(wx.EVT_BUTTON, lambda event: self.show_file(self.index - 1))
        self._next_btn.Bind(wx.EVT_BUTTON, lambda event: self.show_file(self.index + 1))
        self._left.Bind(stc.EVT_STC_UPDATEUI, lambda event: self._sync_scroll(event, self._left, self._right))
        self._right.Bind(stc.EVT_STC_UPDATEUI, lambda event: self._sync_scroll(event, self._right, self._left))
        self.Bind(wx.EVT_CHAR_HOOK, self._on_key)

        self.show_file(index)
        self._right.SetFocus()

    def show_file(self, index: int) -> None:
        if not 0 <= index < len(self._files):
            return
        self.index = index
        file = self._files[index]
        path = f"{file.old_path} → {file.path}" if file.old_path else file.path
        self._path.SetLabelText(path)
        self._path.SetToolTip(path)
        counts = "" if file.insertions is None else f"   +{file.insertions:,} −{file.deletions:,}"
        self._summary.SetLabel(f"{file.status}{counts}")
        self._position.SetLabel(f"File {index + 1:,} of {len(self._files):,}")
        self._previous_btn.Enable(index > 0)
        self._next_btn.Enable(index < len(self._files) - 1)
        self._diff = FileDiff([], [])
        self._render()
        self._load_diff()

    def _load_diff(self) -> None:
        path, commit, file = self._repository_path, self._commit, self._files[self.index]
        whole_file = self._whole_file.GetValue()
        self._set_note("Loading...")

        def on_success(diff: FileDiff) -> None:
            self._diff = diff
            self._set_note(diff.note)
            self._render()

        def on_error(exc: Exception) -> None:
            self._diff = FileDiff([], [])
            self._set_note("Could not read the changes")
            self._render()
            wx.MessageBox(f"Could not read the changes:\n\n{exc}", "Git error", wx.OK | wx.ICON_ERROR, self)

        self._load.run(lambda: git_service.load_file_diff(path, commit, file, whole_file), on_success, on_error)

    def _set_note(self, text: str) -> None:
        self._note.SetLabel(text)
        self.Layout()

    def _render(self) -> None:
        file = self._files[self.index]
        side_by_side = self._side_by_side.GetValue()
        if side_by_side:
            old = [left for left, _right in self._diff.rows]
            new = [right for _left, right in self._diff.rows]
            self._left.show_lines(old, file.old_path or file.path, _margins(old, old=True, new=False))
            self._right.show_lines(new, file.path, _margins(new, old=False, new=True))
            changed = (left is not right for left, right in self._diff.rows)
        else:
            lines = self._diff.lines
            self._right.show_lines(lines, file.path, _margins(lines, old=True, new=True))
            changed = (line.kind in (REMOVED, ADDED) for line in lines)

        if side_by_side and not self._splitter.IsSplit():
            self._left.Show()
            self._splitter.SplitVertically(self._left, self._right)
        elif not side_by_side and self._splitter.IsSplit():
            self._splitter.Unsplit(self._left)

        first_change = next((number for number, is_change in enumerate(changed) if is_change), 0)
        for pane in (self._left, self._right):
            pane.SetFirstVisibleLine(max(0, first_change - 4))

    def _sync_scroll(self, event: stc.StyledTextEvent, source: DiffPane, target: DiffPane) -> None:
        event.Skip()
        if not self._splitter.IsSplit():
            return
        # Setting an equal value would bounce back and forth forever.
        if event.GetUpdated() & stc.STC_UPDATE_V_SCROLL:
            line = source.GetFirstVisibleLine()
            if target.GetFirstVisibleLine() != line:
                target.SetFirstVisibleLine(line)
        if event.GetUpdated() & stc.STC_UPDATE_H_SCROLL:
            offset = source.GetXOffset()
            if target.GetXOffset() != offset:
                target.SetXOffset(offset)

    def _on_layout(self, event: wx.CommandEvent) -> None:
        self._settings.set_diff_side_by_side(self._side_by_side.GetValue())
        self._render()

    def _on_key(self, event: wx.KeyEvent) -> None:
        step = {wx.WXK_UP: -1, wx.WXK_DOWN: 1}.get(event.GetKeyCode())
        if step is None or event.GetModifiers() != wx.MOD_ALT:
            event.Skip()
            return
        self.show_file(self.index + step)


def _margins(lines: Sequence[Optional[DiffLine]], old: bool, new: bool) -> List[str]:
    """Line numbers, followed by the +/− sign of changed lines."""
    numbers = [n for line in lines if line for n in (line.old_number, line.new_number) if n is not None]
    width = len(str(max(numbers, default=0)))

    def margin(line: Optional[DiffLine]) -> str:
        columns = []
        if old:
            columns.append(line.old_number if line else None)
        if new:
            columns.append(line.new_number if line else None)
        sign = {REMOVED: "-", ADDED: "+"}.get(line.kind if line else CONTEXT, " ")
        return " ".join(f"{'' if n is None else n:>{width}}" for n in columns) + f" {sign}"

    return [margin(line) for line in lines]
