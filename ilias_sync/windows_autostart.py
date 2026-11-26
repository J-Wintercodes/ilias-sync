"""Per-user Windows startup support without administrator privileges."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from ilias_sync.runtime import command_for_cli, is_frozen_app


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "ILIAS Sync"


def autostart_command(config_path: Path) -> str:
    arguments = command_for_cli(config_path, "windows-ui", "--background")
    if not is_frozen_app():
        executable = Path(arguments[0])
        pythonw = executable.with_name("pythonw.exe")
        if executable.name.casefold() == "python.exe" and pythonw.is_file():
            arguments[0] = str(pythonw)
    return subprocess.list2cmdline(arguments)


def is_windows_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.QueryValueEx(key, VALUE_NAME)
        return True
    except FileNotFoundError:
        return False


def set_windows_autostart(enabled: bool, *, config_path: Path) -> None:
    if sys.platform != "win32":
        raise OSError("Windows-Autostart ist nur unter Windows verfügbar")
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            winreg.SetValueEx(
                key,
                VALUE_NAME,
                0,
                winreg.REG_SZ,
                autostart_command(config_path),
            )
        else:
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
