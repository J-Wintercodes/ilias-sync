import sys
from pathlib import Path

from ilias_sync.bootstrap import DEFAULT_ILIAS_URL, ensure_initial_config
from ilias_sync.config import load_config


def test_initial_config_is_private_portable_and_created_once(tmp_path: Path) -> None:
    home = tmp_path / "friend"
    config_path = home / ".ilias-sync" / "config.yaml"

    assert ensure_initial_config(config_path, home=home) is True
    config = load_config(config_path)

    assert config.source_path == config_path
    assert config.google_drive_path == home / "Documents" / "ILIAS Downloads"
    assert config.browser == "firefox"
    assert config.sync_interval_minutes == 0
    assert config.remember_browser_login is False
    assert config.auto_submit_saved_login is False
    assert len(config.courses) == 1
    assert config.courses[0].url == DEFAULT_ILIAS_URL
    assert config.courses[0].enabled is False
    if sys.platform != "win32":  # NTFS has no POSIX mode bits
        assert config_path.stat().st_mode & 0o777 == 0o600

    original = config_path.read_text(encoding="utf-8")
    assert ensure_initial_config(config_path, home=home) is False
    assert config_path.read_text(encoding="utf-8") == original
