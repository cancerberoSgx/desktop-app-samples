import wx

from . import cell_format


class PreferencesDialog(wx.Dialog):
    """App-wide (not per-profile) preferences, stored in the `settings`
    key/value table by `MainFrame`: the grid's cell preview length and
    whether the Objects tree lists system schemas."""

    def __init__(self, parent: wx.Window, cell_preview_length: int, show_system_schemas: bool = False) -> None:
        super().__init__(parent, title="Preferences")

        sizer = wx.BoxSizer(wx.VERTICAL)

        grid = wx.FlexGridSizer(cols=2, vgap=8, hgap=8)
        grid.Add(
            wx.StaticText(self, label="Cell preview length (characters):"),
            0,
            wx.ALIGN_CENTER_VERTICAL,
        )
        self._preview_length_ctrl = wx.SpinCtrl(
            self,
            min=cell_format.MIN_PREVIEW_LENGTH,
            max=cell_format.MAX_PREVIEW_LENGTH,
            initial=cell_preview_length,
        )
        grid.Add(self._preview_length_ctrl, 0)
        sizer.Add(grid, 0, wx.ALL, 16)

        hint = wx.StaticText(
            self,
            label=(
                "Longer values are cut off in the results grid. Double-click a cell\n"
                "(or press Enter) to see its full value."
            ),
        )
        hint.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
        sizer.Add(hint, 0, wx.LEFT | wx.RIGHT, 16)

        self._system_schemas_check = wx.CheckBox(self, label="Show system schemas in the Objects tree")
        self._system_schemas_check.SetValue(show_system_schemas)
        sizer.Add(self._system_schemas_check, 0, wx.LEFT | wx.RIGHT | wx.TOP, 16)
        schemas_hint = wx.StaticText(
            self,
            label=(
                "pg_catalog, information_schema, pg_toast… on Postgres, and SQLite's\n"
                "internal sqlite_* tables. Off by default."
            ),
        )
        schemas_hint.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
        sizer.Add(schemas_hint, 0, wx.LEFT | wx.RIGHT | wx.TOP, 16)

        buttons = self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        sizer.Add(buttons, 0, wx.EXPAND | wx.ALL, 16)

        self.SetSizerAndFit(sizer)

    def get_cell_preview_length(self) -> int:
        return self._preview_length_ctrl.GetValue()

    def get_show_system_schemas(self) -> bool:
        return self._system_schemas_check.GetValue()
