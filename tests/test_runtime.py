from pathlib import Path

import ilias_sync.runtime as runtime


def test_source_command_uses_python_module(monkeypatch) -> None:
    monkeypatch.setattr(runtime.sys, "executable", "/example/python")
    monkeypatch.delattr(runtime.sys, "frozen", raising=False)

    config_path = Path("/tmp/config.yaml").resolve()
    assert runtime.command_for_cli(config_path, "sync") == [
        "/example/python",
        "-m",
        "ilias_sync",
        "--config",
        str(config_path),
        "sync",
    ]


def test_frozen_command_reuses_app_executable(monkeypatch) -> None:
    monkeypatch.setattr(runtime.sys, "executable", "/Applications/ILIAS Sync.app/bin")
    monkeypatch.setattr(runtime.sys, "frozen", True, raising=False)

    config_path = Path("/tmp/config.yaml").resolve()
    assert runtime.command_for_cli(config_path, "sync") == [
        "/Applications/ILIAS Sync.app/bin",
        "--config",
        str(config_path),
        "sync",
    ]


def test_macos_app_bundle_path() -> None:
    executable = "/Applications/ILIAS Sync.app/Contents/MacOS/ILIAS Sync"
    assert runtime.macos_app_bundle_path(executable) == Path("/Applications/ILIAS Sync.app").absolute()
    assert runtime.macos_app_bundle_path("/usr/local/bin/ilias-sync") is None


def test_frozen_resource_path_uses_pyinstaller_root(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(runtime.sys, "frozen", True, raising=False)
    monkeypatch.setattr(runtime.sys, "_MEIPASS", str(tmp_path), raising=False)

    assert runtime.resource_path("assets/icon.png") == tmp_path / "assets/icon.png"
