# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_all


playwright_datas, playwright_binaries, playwright_hidden = collect_all("playwright")
pystray_datas, pystray_binaries, pystray_hidden = collect_all("pystray")
pillow_datas, pillow_binaries, pillow_hidden = collect_all("PIL")

a = Analysis(
    ["ilias_sync/app_entry.py"],
    pathex=["."],
    binaries=[*playwright_binaries, *pystray_binaries, *pillow_binaries],
    datas=[
        *playwright_datas,
        *pystray_datas,
        *pillow_datas,
        ("assets/ilias-sync.png", "assets"),
        ("assets/ilias-sync.ico", "assets"),
    ],
    hiddenimports=[
        *playwright_hidden,
        *pystray_hidden,
        *pillow_hidden,
        "tkinter",
        "tkinter.ttk",
        "ilias_sync.windows_app",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["AppKit", "Foundation", "rumps"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ILIAS Sync",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon="assets/ilias-sync.ico",
    version="windows/version_info.txt",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ILIAS Sync",
)
