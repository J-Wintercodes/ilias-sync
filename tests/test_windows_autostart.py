from pathlib import Path

import ilias_sync.windows_autostart as windows_autostart


def test_autostart_command_starts_hidden_windows_ui(monkeypatch) -> None:
    monkeypatch.setattr(windows_autostart, "is_frozen_app", lambda: True)
    monkeypatch.setattr(
        windows_autostart,
        "command_for_cli",
        lambda config, *arguments: [
            r"C:\Program Files\ILIAS Sync\ILIAS Sync.exe",
            "--config",
            str(config),
            *arguments,
        ],
    )

    command = windows_autostart.autostart_command(Path(r"C:\Users\Alex\config.yaml"))

    assert '"C:\\Program Files\\ILIAS Sync\\ILIAS Sync.exe"' in command
    assert "windows-ui --background" in command
