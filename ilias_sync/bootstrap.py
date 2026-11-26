"""First-launch setup for the standalone macOS application."""

from __future__ import annotations

from pathlib import Path

from ilias_sync.config import save_config
from ilias_sync.models import AppConfig, CourseConfig
from ilias_sync.utils import ensure_private_directory


DEFAULT_ILIAS_URL = "https://ilias.uni-mannheim.de/"


def ensure_initial_config(
    config_path: Path,
    *,
    home: Path | None = None,
) -> bool:
    """Create a private, machine-local starter config once.

    The disabled seed entry gives login and course discovery a trustworthy ILIAS
    host before the user has selected courses. No developer paths, course URLs,
    credentials, cookies, or sync history are copied into the application.
    """

    destination = config_path.expanduser().resolve(strict=False)
    if destination.is_file():
        return False

    user_home = (home or Path.home()).expanduser().resolve(strict=False)
    ensure_private_directory(destination.parent)
    starter = AppConfig(
        google_drive_path=user_home / "Documents" / "ILIAS Downloads",
        headless=True,
        browser="firefox",
        remember_browser_login=False,
        auto_submit_saved_login=False,
        sync_interval_minutes=0,
        notifications=True,
        courses=(
            CourseConfig(
                name="ILIAS Mannheim (Kursauswahl)",
                url=DEFAULT_ILIAS_URL,
                target_folder="ILIAS Mannheim",
                enabled=False,
            ),
        ),
        source_path=destination,
    )
    save_config(starter)
    return True
