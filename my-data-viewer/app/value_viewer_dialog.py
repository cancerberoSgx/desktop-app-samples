import threading

import wx
import wx.stc as stc

from . import cell_format

# Above this many characters syntax highlighting is switched off - Scintilla
# copes with multi-MB text, but lexing it all up front is noticeably slow.
_MAX_LEXED_CHARS = 2_000_000


class ValueViewerDialog(wx.Dialog):
    """Read-only viewer for one grid cell's *full* value (the grid itself only
    shows a truncated preview - see `cell_format`). JSON is pretty-printed,
    XML indented, binary shown as a hex dump; formatting runs on a worker
    thread since a multi-MB value can take a while to pretty-print. Uses
    `StyledTextCtrl` rather than `wx.TextCtrl`, which handles multi-MB
    single-line text very poorly on GTK."""

    def __init__(self, parent: wx.Window, column: str, value) -> None:
        super().__init__(
            parent,
            title=f"Value - {column}",
            size=(900, 640),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.MAXIMIZE_BOX,
        )
        self._value = value
        self._column = column
        self._closed = False

        sizer = wx.BoxSizer(wx.VERTICAL)

        self._info_prefix = f"Column: {column}    Type: {cell_format.type_label(value)}"
        self._info_label = wx.StaticText(self, label=self._info_prefix)
        sizer.Add(self._info_label, 0, wx.ALL, 8)

        self._editor = stc.StyledTextCtrl(self)
        font = wx.Font(wx.FontInfo(10).Family(wx.FONTFAMILY_TELETYPE))
        self._editor.StyleSetFont(stc.STC_STYLE_DEFAULT, font)
        self._editor.StyleClearAll()
        self._editor.SetMarginType(1, stc.STC_MARGIN_NUMBER)
        self._editor.SetMarginWidth(1, 56)
        self._editor.SetWrapMode(stc.STC_WRAP_WORD)
        self._editor.SetText("Formatting…")
        self._editor.SetReadOnly(True)
        sizer.Add(self._editor, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 8)

        btn_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self._wrap_check = wx.CheckBox(self, label="Word wrap")
        self._wrap_check.SetValue(True)
        btn_sizer.Add(self._wrap_check, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 16)
        btn_sizer.AddStretchSpacer()
        self._copy_btn = wx.Button(self, label="Copy")
        self._save_btn = wx.Button(self, label="Save to file…")
        close_btn = wx.Button(self, id=wx.ID_CLOSE, label="Close")
        btn_sizer.Add(self._copy_btn, 0, wx.RIGHT, 8)
        btn_sizer.Add(self._save_btn, 0, wx.RIGHT, 8)
        btn_sizer.Add(close_btn, 0)
        sizer.Add(btn_sizer, 0, wx.EXPAND | wx.ALL, 8)

        self.SetSizer(sizer)
        self.SetEscapeId(wx.ID_CLOSE)

        self._copy_btn.Enable(False)
        self._save_btn.Enable(False)
        self._wrap_check.Bind(wx.EVT_CHECKBOX, self._on_wrap_toggled)
        self._copy_btn.Bind(wx.EVT_BUTTON, self._on_copy)
        self._save_btn.Bind(wx.EVT_BUTTON, self._on_save)
        close_btn.Bind(wx.EVT_BUTTON, lambda evt: self.EndModal(wx.ID_CLOSE))
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)

        self._kind = "text"
        self._text = ""
        threading.Thread(target=self._format_in_background, daemon=True).start()

    # ------------------------------------------------------------------
    # Formatting
    # ------------------------------------------------------------------
    def _format_in_background(self) -> None:
        try:
            size = cell_format.value_size(self._value)
            kind, text = cell_format.pretty_text(self._value)
            display, split = cell_format.split_long_lines(text)
        except Exception as exc:  # never leave the dialog stuck on "Formatting…"
            size, kind, text = 0, "text", f"Could not format value: {exc}"
            display, split = text, False
        wx.CallAfter(self._show_text, kind, text, display, split, size)

    def _show_text(self, kind: str, text: str, display: str, split: bool, size: int) -> None:
        if self._closed or not self:
            return
        info = f"{self._info_prefix}    Size: {cell_format.format_size(size)}"
        if split:
            info += "    (very long lines are split for display - Copy and Save use the original value)"
        self._info_label.SetLabel(info)
        self._kind = kind
        self._text = text
        self._apply_lexer(kind if len(display) <= _MAX_LEXED_CHARS else "text")
        self._editor.SetReadOnly(False)
        self._editor.SetText(cell_format.NULL_TEXT if kind == "null" else display)
        self._editor.SetReadOnly(True)
        self._editor.EmptyUndoBuffer()
        self._editor.GotoPos(0)
        self._copy_btn.Enable(kind != "null")
        self._save_btn.Enable(kind != "null")

    def _apply_lexer(self, kind: str) -> None:
        editor = self._editor
        if kind == "json":
            editor.SetLexer(stc.STC_LEX_JSON)
            editor.StyleSetForeground(stc.STC_JSON_PROPERTYNAME, wx.Colour(0, 0, 160))
            editor.StyleSetForeground(stc.STC_JSON_STRING, wx.Colour(163, 21, 21))
            editor.StyleSetForeground(stc.STC_JSON_NUMBER, wx.Colour(0, 128, 128))
            editor.StyleSetForeground(stc.STC_JSON_KEYWORD, wx.Colour(0, 0, 200))
            editor.StyleSetForeground(stc.STC_JSON_OPERATOR, wx.Colour(80, 80, 80))
        elif kind == "xml":
            editor.SetLexer(stc.STC_LEX_XML)
            editor.StyleSetForeground(stc.STC_H_TAG, wx.Colour(0, 0, 160))
            editor.StyleSetForeground(stc.STC_H_ATTRIBUTE, wx.Colour(163, 21, 21))
            editor.StyleSetForeground(stc.STC_H_DOUBLESTRING, wx.Colour(0, 128, 0))
            editor.StyleSetForeground(stc.STC_H_SINGLESTRING, wx.Colour(0, 128, 0))
            editor.StyleSetForeground(stc.STC_H_COMMENT, wx.Colour(110, 110, 110))
        else:
            editor.SetLexer(stc.STC_LEX_NULL)
        if kind == "binary":
            # Hex dump lines are fixed-width columns - wrapping only mangles them.
            self._wrap_check.SetValue(False)
            editor.SetWrapMode(stc.STC_WRAP_NONE)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _on_wrap_toggled(self, event: wx.CommandEvent) -> None:
        self._editor.SetWrapMode(stc.STC_WRAP_WORD if self._wrap_check.GetValue() else stc.STC_WRAP_NONE)

    def _on_copy(self, event: wx.CommandEvent) -> None:
        # Copy what's shown, minus a hex dump's offset/ASCII columns: for
        # binary the useful clipboard form is the plain `\x...` hex string.
        text = cell_format.full_text(self._value) if self._kind == "binary" else self._text
        if wx.TheClipboard.Open():
            wx.TheClipboard.SetData(wx.TextDataObject(text))
            wx.TheClipboard.Close()

    def _on_save(self, event: wx.CommandEvent) -> None:
        is_binary = self._kind == "binary"
        default_ext = {"json": "json", "xml": "xml", "binary": "bin"}.get(self._kind, "txt")
        with wx.FileDialog(
            self,
            "Save value",
            defaultFile=f"{self._column}.{default_ext}",
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        ) as dlg:
            if dlg.ShowModal() != wx.ID_OK:
                return
            path = dlg.GetPath()
        try:
            if is_binary:
                with open(path, "wb") as f:
                    f.write(bytes(self._value))
            else:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(self._text)
        except OSError as exc:
            wx.MessageBox(f"Could not save file:\n\n{exc}", "Save value", wx.OK | wx.ICON_ERROR, self)

    def _on_destroy(self, event: wx.WindowDestroyEvent) -> None:
        if event.GetEventObject() is self:
            self._closed = True
        event.Skip()
