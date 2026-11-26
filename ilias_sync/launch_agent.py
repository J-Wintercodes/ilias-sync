"""Safe, narrowly scoped macOS login-item support."""

from __future__ import annotations

import plistlib
from pathlib import Path

from ilias_sync.models import AppPaths
from ilias_sync.runtime import command_for_cli, is_frozen_app, macos_app_bundle_path
from ilias_sync.utils import atomic_write_text, ensure_private_directory


LAUNCH_AGENT_LABEL = "de.uni-mannheim.ilias-sync"


def launch_agent_path(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"


def is_launch_at_login_enabled(home: Path | None = None) -> bool:
    return launch_agent_path(home).is_file()


def set_launch_at_login(
    enabled: bool,
    *,
    config_path: Path,
    app_paths: AppPaths,
    python_executable: str | None = None,
    home: Path | None = None,
) -> Path:
    """Install or remove only this application's LaunchAgent definition."""

    destination = launch_agent_path(home)
    if not enabled:
        destination.unlink(missing_ok=True)
        return destination

    ensure_private_directory(app_paths.root)
    ensure_private_directory(app_paths.logs)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if python_executable is not None:
        program_arguments = [
            python_executable,
            "-m",
            "ilias_sync",
            "--config",
            str(config_path.resolve()),
            "menubar",
        ]
    elif is_frozen_app():
        app_bundle = macos_app_bundle_path()
        if app_bundle is None:
            raise OSError("Pfad des ILIAS-Sync-App-Bundles konnte nicht ermittelt werden")
        if app_bundle.is_relative_to(Path("/Volumes")):
            raise OSError(
                "Bitte ILIAS Sync zuerst in den Programme-Ordner ziehen und dann "
                "‚Bei Anmeldung starten‘ aktivieren"
            )
        program_arguments = ["/usr/bin/open", "-g", str(app_bundle)]
    else:
        program_arguments = command_for_cli(config_path, "menubar")
    payload = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": program_arguments,
        "WorkingDirectory": str(config_path.resolve().parent),
        "RunAtLoad": True,
        "ProcessType": "Interactive",
        "StandardOutPath": str(app_paths.logs / "menubar.stdout.log"),
        "StandardErrorPath": str(app_paths.logs / "menubar.stderr.log"),
    }
    content = plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True).decode("utf-8")
    atomic_write_text(destination, content, mode=0o600)
    return destination
