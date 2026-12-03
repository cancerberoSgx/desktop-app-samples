# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[
        ('VERSION', '.'),
        ('app/db/migrations', 'app/db/migrations'),
        ('app/assets/icons', 'app/assets/icons'),
    ],
    # SQLAlchemy imports DBAPI drivers by name at runtime, which PyInstaller
    # can't see - list the ones the drivers in app/drivers.py rely on.
    hiddenimports=['pymysql', 'psycopg2'],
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
    name='mydataviewer',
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
    icon='app/assets/icons/mydataviewer.ico',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='mydataviewer',
)

app = BUNDLE(
    coll,
    name='mydataviewer.app',
    icon='app/assets/icons/mydataviewer.icns',
    bundle_identifier=None,
)
