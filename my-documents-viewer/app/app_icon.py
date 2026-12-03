import wx

from .db.paths import project_root

# Must match the .desktop file's name/StartupWMClass and the hicolor icon
# name aur/PKGBUILD installs - see main.py for why the program name matters.
APP_ID = "mydocumentsviewer"


def icons_dir():
    """app/assets/icons - resolved through project_root() so it works both
    from source and from a PyInstaller build (mydocumentsviewer.spec bundles the
    directory under the same relative path)."""
    return project_root() / "app" / "assets" / "icons"


def app_icon_bundle() -> wx.IconBundle:
    """Every pre-rendered size of the app icon, so the window manager can
    pick the closest one (title bar, Alt-Tab, taskbar) instead of scaling a
    single bitmap. Empty bundle (= generic icon) if the files are missing."""
    bundle = wx.IconBundle()
    for path in sorted(icons_dir().glob(f"{APP_ID}-*.png")):
        icon = wx.Icon(str(path), wx.BITMAP_TYPE_PNG)
        if icon.IsOk():
            bundle.AddIcon(icon)
    return bundle
