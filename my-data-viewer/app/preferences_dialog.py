import wx

from . import cell_format


class PreferencesDialog(wx.Dialog):
    """App-wide (not per-profile) preferences, stored in the `settings`
    key/value table by `MainFrame`. Currently just the grid's cell preview
    length."""

    def __init__(self, parent: wx.Window, cell_preview_length: int) -> None:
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

        buttons = self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        sizer.Add(buttons, 0, wx.EXPAND | wx.ALL, 16)

        self.SetSizerAndFit(sizer)

    def get_cell_preview_length(self) -> int:
        return self._preview_length_ctrl.GetValue()
