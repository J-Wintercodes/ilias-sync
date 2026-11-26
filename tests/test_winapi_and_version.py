"""64-Bit-sichere Win32-Signaturen und Versionsabgleich für die Windows-Dateiversion."""

from __future__ import annotations

import ctypes
import importlib.util
import shutil
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Win32-API nur unter Windows")


@windows_only
def test_signaturen_gesetzt_und_getrennt_von_ctypes_windll() -> None:
    from ctypes import wintypes

    from ilias_sync import winapi

    k = winapi.kernel32()
    assert k.CreateEventW.restype is wintypes.HANDLE
    assert k.WaitForSingleObject.argtypes == [wintypes.HANDLE, wintypes.DWORD]
    assert winapi.user32().OpenDesktopW.restype is wintypes.HANDLE
    # Die gemeinsame ctypes.windll-Instanz (von pystray genutzt) bleibt unverändert
    assert ctypes.windll.kernel32.CreateEventW.restype is ctypes.c_int


@windows_only
def test_event_und_mutex_ablauf_wie_in_der_app() -> None:
    from ilias_sync import winapi

    k = winapi.kernel32()
    name = f"Local\\ILIASSyncTest-{uuid.uuid4()}"
    mutex = k.CreateMutexW(None, False, name + "-mutex")
    assert mutex and winapi.last_error() != winapi.ERROR_ALREADY_EXISTS
    zweite = k.CreateMutexW(None, False, name + "-mutex")
    assert winapi.last_error() == winapi.ERROR_ALREADY_EXISTS
    k.CloseHandle(zweite)

    event = k.CreateEventW(None, False, False, name)
    assert event
    assert k.WaitForSingleObject(event, 0) != winapi.WAIT_OBJECT_0  # noch nicht gesetzt
    andere = k.OpenEventW(winapi.EVENT_MODIFY_STATE, False, name)
    assert andere
    assert k.SetEvent(andere)
    assert k.WaitForSingleObject(event, 1000) == winapi.WAIT_OBJECT_0
    for h in (andere, event, mutex):
        assert k.CloseHandle(h)


def _load_sync_script():
    spec = importlib.util.spec_from_file_location("sync_version_info", ROOT / "scripts" / "sync_version_info.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_version_info_folgt_pyproject(tmp_path: Path) -> None:
    mod = _load_sync_script()
    shutil.copy(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    (tmp_path / "windows").mkdir()
    alt = (ROOT / "windows" / "version_info.txt").read_text(encoding="utf-8")
    alt = alt.replace("0, 3, 4, 0", "0, 3, 1, 0").replace("u'0.3.4'", "u'0.3.1'")
    (tmp_path / "windows" / "version_info.txt").write_text(alt, encoding="utf-8")

    mod.main(tmp_path)

    neu = (tmp_path / "windows" / "version_info.txt").read_text(encoding="utf-8")
    version = mod.read_version(tmp_path / "pyproject.toml")
    teile = (version.split(".") + ["0"] * 4)[:4]
    assert f"filevers=({', '.join(teile)})" in neu
    assert f"prodvers=({', '.join(teile)})" in neu
    assert f"u'FileVersion', u'{version}'" in neu
    assert f"u'ProductVersion', u'{version}'" in neu
    assert "0.3.1" not in neu


def test_eingecheckte_version_info_ist_aktuell() -> None:
    mod = _load_sync_script()
    version = mod.read_version(ROOT / "pyproject.toml")
    text = (ROOT / "windows" / "version_info.txt").read_text(encoding="utf-8")
    assert mod.render(text, version) == text
