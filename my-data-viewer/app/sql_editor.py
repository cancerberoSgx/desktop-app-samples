import wx
import wx.stc as stc


class SqlEditor(stc.StyledTextCtrl):
    """A textarea with SQL syntax highlighting, via Scintilla's built-in SQL
    lexer (no external dependency - wx.stc ships with wxPython)."""

    _KEYWORDS = (
        "select insert update delete from where join inner outer left right full "
        "on group by having order limit offset as into values set create table "
        "drop alter add column primary key foreign references not null default "
        "and or in is like between exists union all distinct case when then else "
        "end asc desc with view index using cast"
    )

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent)
        self.SetLexer(stc.STC_LEX_SQL)
        self.SetKeyWords(0, self._KEYWORDS)

        font = wx.Font(10, wx.FONTFAMILY_TELETYPE, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL)
        self.StyleSetFont(stc.STC_STYLE_DEFAULT, font)
        self.StyleClearAll()
        self.StyleSetForeground(stc.STC_SQL_COMMENT, wx.Colour(110, 110, 110))
        self.StyleSetForeground(stc.STC_SQL_COMMENTLINE, wx.Colour(110, 110, 110))
        self.StyleSetForeground(stc.STC_SQL_COMMENTDOC, wx.Colour(110, 110, 110))
        self.StyleSetForeground(stc.STC_SQL_NUMBER, wx.Colour(0, 128, 128))
        self.StyleSetForeground(stc.STC_SQL_STRING, wx.Colour(163, 21, 21))
        self.StyleSetForeground(stc.STC_SQL_CHARACTER, wx.Colour(163, 21, 21))
        self.StyleSetForeground(stc.STC_SQL_WORD, wx.Colour(0, 0, 200))
        self.StyleSetBold(stc.STC_SQL_WORD, True)
        self.StyleSetForeground(stc.STC_SQL_OPERATOR, wx.Colour(80, 0, 80))

        self.SetMarginType(1, stc.STC_MARGIN_NUMBER)
        self.SetMarginWidth(1, 32)
        self.SetTabWidth(4)
        self.SetUseTabs(False)

    def clear_and_disable(self) -> None:
        self.SetReadOnly(False)
        self.SetText("")
        self.EmptyUndoBuffer()
        self.SetSavePoint()
        self.Enable(False)

    def load_content(self, content: str, mark_dirty: bool = False) -> None:
        self.Enable(True)
        self.SetReadOnly(False)
        self.SetText(content)
        self.EmptyUndoBuffer()
        if not mark_dirty:
            self.SetSavePoint()
