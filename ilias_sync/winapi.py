"""Win32-Funktionen mit expliziten ctypes-Signaturen (64-Bit-sicher).

Ohne ``argtypes``/``restype`` behandelt ctypes jeden Rückgabewert als 32-Bit
``c_int``: Handles (HANDLE, HWND, HDESK) über 0x7FFFFFFF würden abgeschnitten,
und Aufrufe wie ``WaitForSingleObject`` scheitern dann mit ``WAIT_FAILED``.

Bewusst eigene ``WinDLL``-Instanzen statt ``ctypes.windll``: Signaturen auf dem
gemeinsamen ``ctypes.windll.user32`` würden auch andere Bibliotheken (z. B.
pystray) betreffen. ``use_last_error=True`` macht ``ctypes.get_last_error()``
zuverlässig.
"""

from __future__ import annotations

import ctypes
from functools import lru_cache
from typing import Any

ERROR_ALREADY_EXISTS = 183
INFINITE = 0xFFFFFFFF
WAIT_OBJECT_0 = 0
EVENT_MODIFY_STATE = 0x0002
SW_RESTORE = 9


def _sig(func: Any, argtypes: list[Any], restype: Any) -> None:
    func.argtypes = argtypes
    func.restype = restype


@lru_cache(maxsize=1)
def kernel32() -> Any:
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    _sig(k.CreateMutexW, [w.LPVOID, w.BOOL, w.LPCWSTR], w.HANDLE)
    _sig(k.CreateEventW, [w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR], w.HANDLE)
    _sig(k.OpenEventW, [w.DWORD, w.BOOL, w.LPCWSTR], w.HANDLE)
    _sig(k.SetEvent, [w.HANDLE], w.BOOL)
    _sig(k.WaitForSingleObject, [w.HANDLE, w.DWORD], w.DWORD)
    _sig(k.CloseHandle, [w.HANDLE], w.BOOL)
    return k


@lru_cache(maxsize=1)
def wndenumproc() -> Any:
    from ctypes import wintypes as w

    return ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)


@lru_cache(maxsize=1)
def user32() -> Any:
    from ctypes import wintypes as w

    u = ctypes.WinDLL("user32", use_last_error=True)
    _sig(u.OpenDesktopW, [w.LPCWSTR, w.DWORD, w.BOOL, w.DWORD], w.HANDLE)  # HDESK
    _sig(u.SetThreadDesktop, [w.HANDLE], w.BOOL)
    _sig(u.IsWindowVisible, [w.HWND], w.BOOL)
    _sig(u.GetWindowTextLengthW, [w.HWND], ctypes.c_int)
    _sig(u.GetWindowTextW, [w.HWND, w.LPWSTR, ctypes.c_int], ctypes.c_int)
    _sig(u.ShowWindow, [w.HWND, ctypes.c_int], w.BOOL)
    _sig(u.SetForegroundWindow, [w.HWND], w.BOOL)
    _sig(u.EnumWindows, [wndenumproc(), w.LPARAM], w.BOOL)
    return u


def last_error() -> int:
    return ctypes.get_last_error()
