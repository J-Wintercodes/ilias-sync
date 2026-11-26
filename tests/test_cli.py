from dataclasses import replace
from pathlib import Path

from typer.testing import CliRunner

import ilias_sync.cli as cli
from ilias_sync.auth import AuthCheck, AuthState
from ilias_sync.database import SyncDatabase
from ilias_sync.downloader import DownloadExcluded
from ilias_sync.models import CrawlResult, RemoteFile
from ilias_sync.utils import get_app_paths


runner = CliRunner()


def test_status_and_list_courses_are_browser_free(
    tmp_path: Path, monkeypatch
) -> None:
    drive = tmp_path / "drive"
    drive.mkdir()
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                f'google_drive_path: "{drive.as_posix()}"',
                "headless: true",
                "courses:",
                '  - name: "Programmierung"',
                '    url: "https://ilias.example.edu/course?ref_id=123"',
                '    target_folder: "Programmierung"',
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "get_app_paths", lambda: get_app_paths(tmp_path / "home"))

    status_result = runner.invoke(cli.app, ["--config", str(config_path), "status"])
    courses_result = runner.invoke(
        cli.app, ["--config", str(config_path), "list-courses"]
    )

    assert status_result.exit_code == 0, status_result.output
    assert "Zielordner" in status_result.output
    assert courses_result.exit_code == 0, courses_result.output
    assert "Programmierung" in courses_result.output


def test_sync_caches_excluded_server_extension_without_repeat_download(
    tmp_path: Path, monkeypatch
) -> None:
    drive = tmp_path / "drive"
    drive.mkdir()
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                f'google_drive_path: "{drive.as_posix()}"',
                "headless: true",
                "excluded_extensions: [.mp4]",
                "courses:",
                '  - name: "Kurs"',
                '    url: "https://ilias.example.edu/goto.php/crs/123"',
                '    target_folder: "Kurs"',
            ]
        ),
        encoding="utf-8",
    )
    paths = get_app_paths(tmp_path / "home")
    monkeypatch.setattr(cli, "get_app_paths", lambda: paths)
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Videos",
        filename="VL01",
        download_url="https://ilias.example.edu/ilias.php?cmd=sendfile&ref_id=44&v=1",
        ilias_object_id="44",
        remote_version="1",
    )

    class FakeBrowser:
        page = object()

        def close(self) -> None:
            return None

    monkeypatch.setattr(cli, "_open_session", lambda *_args, **_kwargs: FakeBrowser())
    monkeypatch.setattr(
        cli,
        "inspect_auth_state",
        lambda *_args, **_kwargs: AuthCheck(AuthState.AUTHENTICATED, "test"),
    )
    monkeypatch.setattr(
        cli,
        "discover_files",
        lambda *_args, **_kwargs: CrawlResult((remote,), (), 1),
    )
    downloads = []

    def excluded_download(*_args, **_kwargs):
        downloads.append(True)
        raise DownloadExcluded("VL01.mp4")

    monkeypatch.setattr(cli, "download_remote_file", excluded_download)

    first = runner.invoke(cli.app, ["--config", str(config_path), "sync"])
    second = runner.invoke(cli.app, ["--config", str(config_path), "sync"])

    remote = replace(remote, remote_version="2")
    third = runner.invoke(cli.app, ["--config", str(config_path), "sync"])

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert third.exit_code == 0, third.output
    assert len(downloads) == 2
    assert "ausgeschlossen" in first.output
    assert "ausgeschlossen" in second.output
    assert not list(drive.rglob("*.mp4"))
    with SyncDatabase(paths.database, writable=False) as database:
        assert database.find_excluded(remote).server_filename == "VL01.mp4"


def test_sync_output_lists_new_file_names(
    tmp_path: Path, monkeypatch
) -> None:
    drive = tmp_path / "drive"
    drive.mkdir()
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                f'google_drive_path: "{drive.as_posix()}"',
                "headless: true",
                "courses:",
                '  - name: "Kurs"',
                '    url: "https://ilias.example.edu/goto.php/crs/123"',
                '    target_folder: "Kurs"',
            ]
        ),
        encoding="utf-8",
    )
    paths = get_app_paths(tmp_path / "home")
    monkeypatch.setattr(cli, "get_app_paths", lambda: paths)
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Uebungen",
        filename="Uebung_01.pdf",
        download_url="https://ilias.example.edu/file.pdf",
        ilias_object_id="99",
        remote_version="1",
    )

    class FakeBrowser:
        page = object()

        def close(self) -> None:
            return None

    monkeypatch.setattr(cli, "_open_session", lambda *_args, **_kwargs: FakeBrowser())
    monkeypatch.setattr(
        cli,
        "inspect_auth_state",
        lambda *_args, **_kwargs: AuthCheck(AuthState.AUTHENTICATED, "test"),
    )
    monkeypatch.setattr(
        cli,
        "discover_files",
        lambda *_args, **_kwargs: CrawlResult((remote,), (), 1),
    )

    result = runner.invoke(cli.app, ["--config", str(config_path), "sync", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "Ergebnis:" in result.output
    assert "1 neue Dateien" in result.output
    assert "• Uebungen/Uebung_01.pdf" in result.output


def test_sync_output_multiple_courses_prefixes_course_name(
    tmp_path: Path, monkeypatch
) -> None:
    drive = tmp_path / "drive"
    drive.mkdir()
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "\n".join(
            [
                f'google_drive_path: "{drive.as_posix()}"',
                "headless: true",
                "courses:",
                '  - name: "Kurs A"',
                '    url: "https://ilias.example.edu/goto.php/crs/1"',
                '    target_folder: "Kurs A"',
                '  - name: "Kurs B"',
                '    url: "https://ilias.example.edu/goto.php/crs/2"',
                '    target_folder: "Kurs B"',
            ]
        ),
        encoding="utf-8",
    )
    paths = get_app_paths(tmp_path / "home")
    monkeypatch.setattr(cli, "get_app_paths", lambda: paths)
    remote = RemoteFile(
        course_name="Kurs A",
        remote_path="Uebungen",
        filename="Blatt1.pdf",
        download_url="https://ilias.example.edu/file.pdf",
        ilias_object_id="101",
        remote_version="1",
    )

    class FakeBrowser:
        page = object()

        def close(self) -> None:
            return None

        def navigate(self, _url: str):
            return None

    monkeypatch.setattr(cli, "_open_session", lambda *_args, **_kwargs: FakeBrowser())
    monkeypatch.setattr(
        cli,
        "inspect_auth_state",
        lambda *_args, **_kwargs: AuthCheck(AuthState.AUTHENTICATED, "test"),
    )
    monkeypatch.setattr(
        cli,
        "discover_files",
        lambda _browser, course, **_kwargs: CrawlResult((remote,), (), 1)
        if course.name == "Kurs A"
        else CrawlResult((), (), 1),
    )

    result = runner.invoke(cli.app, ["--config", str(config_path), "sync", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "Ergebnis:" in result.output
    assert "1 neue Dateien" in result.output
    assert "• Kurs A: Uebungen/Blatt1.pdf" in result.output


