# -*- mode: python ; coding: utf-8 -*-

import os

from PyInstaller.utils.hooks import collect_all


playwright_datas, playwright_binaries, playwright_hidden = collect_all("playwright")
rumps_datas, rumps_binaries, rumps_hidden = collect_all("rumps")
target_arch = os.environ.get("ILIAS_SYNC_TARGET_ARCH") or None

a = Analysis(
    ["ilias_sync/app_entry.py"],
    pathex=["."],
    binaries=[*playwright_binaries, *rumps_binaries],
    datas=[*playwright_datas, *rumps_datas],
    hiddenimports=[
        *playwright_hidden,
        *rumps_hidden,
        "AppKit",
        "Foundation",
        "ilias_sync.menubar",
    ],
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
    name="ILIAS Sync",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=target_arch,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ILIAS Sync",
)
app = BUNDLE(
    coll,
    name="ILIAS Sync.app",
    icon="assets/ilias-sync.icns",
    bundle_identifier="de.uni-mannheim.ilias-sync",
    version="0.3.4",
    info_plist={
        "CFBundleDisplayName": "ILIAS Sync",
        "CFBundleName": "ILIAS Sync",
        "CFBundleShortVersionString": "0.3.4",
        "CFBundleVersion": "7",
        "LSUIElement": True,
        "LSMinimumSystemVersion": "13.0",
        "NSHighResolutionCapable": True,
    },
)
