import plistlib
from pathlib import Path

import ilias_sync.launch_agent as launch_agent
from ilias_sync.launch_agent import (
    is_launch_at_login_enabled,
    set_launch_at_login,
)
from ilias_sync.utils import get_app_paths


def test_launch_agent_can_be_enabled_and_disabled(tmp_path: Path) -> None:
    home = tmp_path / "home"
    config_path = tmp_path / "config.yaml"
    config_path.write_text("courses: []\n", encoding="utf-8")
    paths = get_app_paths(home)

    plist_path = set_launch_at_login(
        True,
        config_path=config_path,
        app_paths=paths,
        python_executable="/example/python",
        home=home,
    )

    assert is_launch_at_login_enabled(home)
    with plist_path.open("rb") as handle:
        payload = plistlib.load(handle)
    assert payload["ProgramArguments"] == [
        "/example/python",
        "-m",
        "ilias_sync",
        "--config",
        str(config_path),
        "menubar",
    ]

    set_launch_at_login(
        False,
        config_path=config_path,
        app_paths=paths,
        home=home,
    )
    assert not is_launch_at_login_enabled(home)


def test_frozen_launch_agent_opens_app_bundle(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    config_path = home / ".ilias-sync" / "config.yaml"
    config_path.parent.mkdir(parents=True)
    config_path.write_text("courses: []\n", encoding="utf-8")
    paths = get_app_paths(home)
    app_bundle = tmp_path / "Applications" / "ILIAS Sync.app"

    monkeypatch.setattr(launch_agent, "is_frozen_app", lambda: True)
    monkeypatch.setattr(launch_agent, "macos_app_bundle_path", lambda: app_bundle)

    plist_path = set_launch_at_login(
        True,
        config_path=config_path,
        app_paths=paths,
        home=home,
    )

    with plist_path.open("rb") as handle:
        payload = plistlib.load(handle)
    assert payload["ProgramArguments"] == ["/usr/bin/open", "-g", str(app_bundle)]
