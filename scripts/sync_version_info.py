"""Überträgt die Version aus pyproject.toml nach windows/version_info.txt.

Wird von scripts/build_windows_app.ps1 vor PyInstaller aufgerufen, damit die
Dateieigenschaften der .exe nie wieder hinter der Paketversion zurückbleiben.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_version(pyproject: Path) -> str:
    version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    if not re.fullmatch(r"\d+(\.\d+){0,3}", version):
        raise ValueError(f"Version {version!r} lässt sich nicht als Windows-Dateiversion abbilden")
    return version


def render(text: str, version: str) -> str:
    parts = [int(p) for p in version.split(".")]
    parts = (parts + [0, 0, 0, 0])[:4]
    tup = "(" + ", ".join(str(p) for p in parts) + ")"
    text = re.sub(r"(filevers=)\([^)]*\)", rf"\g<1>{tup}", text)
    text = re.sub(r"(prodvers=)\([^)]*\)", rf"\g<1>{tup}", text)
    text = re.sub(r"(StringStruct\(u'FileVersion', u')[^']*(')", rf"\g<1>{version}\g<2>", text)
    text = re.sub(r"(StringStruct\(u'ProductVersion', u')[^']*(')", rf"\g<1>{version}\g<2>", text)
    return text


def main(root: Path = ROOT) -> int:
    version = read_version(root / "pyproject.toml")
    target = root / "windows" / "version_info.txt"
    old = target.read_text(encoding="utf-8")
    new = render(old, version)
    if new != old:
        target.write_text(new, encoding="utf-8")
        print(f"windows/version_info.txt -> {version}")
    else:
        print(f"windows/version_info.txt ist aktuell ({version})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
