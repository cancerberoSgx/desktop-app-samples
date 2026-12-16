import sys

import wx

from app.app_icon import APP_ID
from app.frame import MainFrame


def main() -> None:
    # GTK names the program (and so the window's X11 WM_CLASS / Wayland
    # app_id) after argv[0] - "main.py" when run from source or via the AUR
    # launcher. Desktop environments match that against the .desktop file's
    # StartupWMClass to pick the taskbar/menu icon and group windows, so
    # give it the app's own id. Must happen before wx.App() initialises GTK.
    sys.argv[0] = APP_ID
    app = wx.App(False)
    frame = MainFrame()
    frame.Show()
    app.MainLoop()


if __name__ == "__main__":
    main()
