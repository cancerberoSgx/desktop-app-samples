import sys

import wx

from app import theme
from app.app_icon import APP_ID
from app.frame import MainFrame, read_setting_before_app


def main() -> None:
    # Native widgets can only be themed before the toolkit starts.
    override = theme.apply_native_theme(read_setting_before_app(theme.THEME_SETTING_KEY))
    # GTK names the program (and so the window's X11 WM_CLASS / Wayland
    # app_id) after argv[0] - "main.py" when run from source or via the AUR
    # launcher. Desktop environments match that against the .desktop file's
    # StartupWMClass to pick the taskbar/menu icon and group windows, so
    # give it the app's own id. Must happen before wx.App() initialises GTK.
    sys.argv[0] = APP_ID
    app = wx.App(False)
    theme.forget_native_override(override)
    # `myimageeditor photo.jpg` opens it (also what "Open with" passes).
    frame = MainFrame(initial_path=sys.argv[1] if len(sys.argv) > 1 else None)
    frame.Show()
    app.MainLoop()


if __name__ == "__main__":
    main()
