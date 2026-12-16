import wx

from .repositories import SettingsRepository


class PreferencesDialog(wx.Dialog):
    """File > Preferences, stored in the `settings` key/value table."""

    def __init__(self, parent: wx.Window, settings_repository: SettingsRepository) -> None:
        super().__init__(parent, title="Preferences")
        self._settings = settings_repository

        self._dates = wx.RadioBox(
            self,
            label="Dates",
            choices=["Relative (3 days ago)", "Absolute (2026-01-31 18:30)"],
            majorDimension=1,
            style=wx.RA_SPECIFY_COLS,
        )
        self._dates.SetSelection(0 if settings_repository.get_relative_dates() else 1)
        self._reopen = wx.CheckBox(self, label="Reopen the last project on startup")
        self._reopen.SetValue(settings_repository.get_reopen_last_project())

        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(self._dates, 0, wx.EXPAND | wx.ALL, 16)
        sizer.Add(self._reopen, 0, wx.LEFT | wx.RIGHT, 16)
        sizer.Add(self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL), 0, wx.EXPAND | wx.ALL, 16)
        self.SetSizerAndFit(sizer)
        self.CentreOnParent()

    def save(self) -> None:
        self._settings.set_relative_dates(self._dates.GetSelection() == 0)
        self._settings.set_reopen_last_project(self._reopen.GetValue())
