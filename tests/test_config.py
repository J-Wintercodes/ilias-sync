from pathlib import Path

import pytest

from dataclasses import replace

from ilias_sync.config import ConfigurationError, load_config, save_config, select_course


def write_config(path: Path, *, target_folder: str = "Programmierung") -> None:
    path.write_text(
        "\n".join(
            [
                f'google_drive_path: "{(path.parent / "drive").as_posix()}"',
                "headless: true",
                "courses:",
                '  - name: "Programmierung"',
                '    url: "https://ilias.example.edu/goto.php?ref_id=123"',
                f'    target_folder: "{target_folder}"',
            ]
        ),
        encoding="utf-8",
    )


def test_load_config(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)

    config = load_config(config_path)

    assert config.headless is True
    assert config.browser == "chromium"
    assert config.remember_browser_login is False
    assert config.auto_submit_saved_login is False
    assert config.sync_interval_minutes == 0
    assert config.notifications is True
    assert config.excluded_extensions == ()
    assert config.courses[0].include_folders is None
    assert config.google_drive_path == (tmp_path / "drive").resolve()
    assert config.courses[0].name == "Programmierung"
    assert select_course(config, "programmierung") == config.courses[0]


def test_rejects_placeholder_url(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"""
google_drive_path: "{(tmp_path / 'drive').as_posix()}"
courses:
  - name: "Kurs"
    url: "ILIAS_KURS_URL_HIER"
    target_folder: "Kurs"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ConfigurationError, match="vollstaendige http"):
        load_config(config_path)


def test_rejects_embedded_url_credentials(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"""
google_drive_path: "{(tmp_path / 'drive').as_posix()}"
courses:
  - name: "Kurs"
    url: "https://uni-id:passwort@ilias.example.edu/kurs"
    target_folder: "Kurs"
""".strip(),
        encoding="utf-8",
    )

    with pytest.raises(ConfigurationError, match="Zugangsdaten"):
        load_config(config_path)


@pytest.mark.parametrize("target", ["../ausserhalb", "/absolut", "."])
def test_rejects_unsafe_target_folder(tmp_path: Path, target: str) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path, target_folder=target)

    with pytest.raises(ConfigurationError, match="target_folder"):
        load_config(config_path)


def test_menu_settings_round_trip_through_yaml(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    config = load_config(config_path)

    save_config(
        replace(
            config,
            browser="firefox",
            remember_browser_login=True,
            auto_submit_saved_login=True,
            headless=False,
            sync_interval_minutes=60,
            notifications=False,
            excluded_extensions=("MP4", ".mov"),
            courses=(replace(config.courses[0], include_folders=("Vorlesung",)),),
        )
    )
    reloaded = load_config(config_path)

    assert reloaded.browser == "firefox"
    assert reloaded.remember_browser_login is True
    assert reloaded.auto_submit_saved_login is True
    assert reloaded.headless is False
    assert reloaded.sync_interval_minutes == 60
    assert reloaded.notifications is False
    assert reloaded.excluded_extensions == (".mp4", ".mov")
    assert reloaded.courses[0].include_folders == ("Vorlesung",)


def test_auto_submit_requires_saved_browser_login(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    config = load_config(config_path)

    with pytest.raises(ConfigurationError, match="Browser-Passwortspeicher"):
        save_config(replace(config, auto_submit_saved_login=True))


def test_rejects_invalid_excluded_extension(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    config = load_config(config_path)

    with pytest.raises(ConfigurationError, match="Dateiendung"):
        save_config(replace(config, excluded_extensions=("../mp4",)))


@pytest.mark.parametrize("minutes", [0, 60, 180, 360, 720, 1440])
def test_supported_sync_intervals_round_trip(tmp_path: Path, minutes: int) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    config = load_config(config_path)

    save_config(replace(config, sync_interval_minutes=minutes))

    assert load_config(config_path).sync_interval_minutes == minutes


@pytest.mark.parametrize("legacy_minutes", [15, 30])
def test_legacy_short_sync_intervals_are_upgraded_to_hourly(
    tmp_path: Path, legacy_minutes: int
) -> None:
    config_path = tmp_path / "config.yaml"
    write_config(config_path)
    with config_path.open("a", encoding="utf-8") as config_file:
        config_file.write(f"\nsync_interval_minutes: {legacy_minutes}\n")

    assert load_config(config_path).sync_interval_minutes == 60
