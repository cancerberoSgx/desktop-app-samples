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
    # An optional path (relative or absolute) to open on startup instead of
    # restoring the last-opened folder - `myfileviewer <path>`. A folder
    # opens directly; a file opens via its parent folder with the file
    # selected/scrolled into view - see MainFrame._restore_last_folder /
    # FolderExplorerPage.open_path.
    initial_path = sys.argv[1] if len(sys.argv) > 1 else None
    frame = MainFrame(initial_path=initial_path)
    frame.Show()
    app.MainLoop()


if __name__ == "__main__":
    main()
