"""Runtime helpers shared by source and frozen macOS app execution."""

from __future__ import annotations

import sys
from pathlib import Path


def is_frozen_app() -> bool:
    return bool(getattr(sys, "frozen", False))


def macos_app_bundle_path(executable: str | Path | None = None) -> Path | None:
    """Return the surrounding .app bundle for a frozen macOS executable."""

    candidate = Path(executable or sys.executable).expanduser().absolute()
    for path in (candidate, *candidate.parents):
        if path.suffix.casefold() == ".app":
            return path
    return None


def resource_path(relative: str | Path) -> Path:
    """Resolve a bundled data file in source and PyInstaller executions."""

    if is_frozen_app():
        root = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    else:
        root = Path(__file__).resolve().parent.parent
    return root / relative


def command_for_cli(config_path: Path, *arguments: str) -> list[str]:
    config = str(config_path.resolve(strict=False))
    if is_frozen_app():
        return [sys.executable, "--config", config, *arguments]
    return [sys.executable, "-m", "ilias_sync", "--config", config, *arguments]
