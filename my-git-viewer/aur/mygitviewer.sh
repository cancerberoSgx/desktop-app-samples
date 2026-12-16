#!/bin/sh
# Launcher installed by the my-git-viewer AUR package at /usr/bin/mygitviewer.
# The app's main.py + app/ package live under /usr/lib/mygitviewer/ instead of
# Python's shared site-packages (see aur/PKGBUILD for why) - PYTHONPATH points at
# that private directory so `from app.frame import MainFrame` in main.py resolves.
exec env PYTHONPATH="/usr/lib/mygitviewer${PYTHONPATH:+:$PYTHONPATH}" python3 /usr/lib/mygitviewer/main.py "$@"
