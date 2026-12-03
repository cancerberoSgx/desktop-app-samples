# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

# sqlite-vec ships its loadable extension (vec0.so/.dylib/.dll) as package
# data rather than importable Python, so it needs collecting explicitly -
# PyInstaller's default module scan won't find it on its own.
datas = [('app/db/migrations', 'app/db/migrations'), ('app/assets/icons', 'app/assets/icons'), ('VERSION', '.')]
datas += collect_data_files('sqlite_vec')
# ...but collect_data_files skips shared libraries, and collect_dynamic_libs
# only matches lib*.so*/lib*.dylib/*.dll by default - vec0.so has no "lib"
# prefix, so the patterns are spelled out. Without this the frozen app dies
# at startup with "vec0.so: cannot open shared object file".
binaries = collect_dynamic_libs('sqlite_vec', search_patterns=['*.so', '*.dylib', '*.dll'])

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=['sqlite_vec'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='mydocumentsviewer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='app/assets/icons/mydocumentsviewer.ico',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='mydocumentsviewer',
)

app = BUNDLE(
    coll,
    name='mydocumentsviewer.app',
    icon='app/assets/icons/mydocumentsviewer.icns',
    bundle_identifier=None,
)
