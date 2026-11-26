import errno
from pathlib import Path

import ilias_sync.downloader as downloader_module

import pytest

from ilias_sync.downloader import DownloadExcluded, download_remote_file, sha256_file
from ilias_sync.models import RemoteFile


def test_sha256_file(tmp_path: Path) -> None:
    path = tmp_path / "test.pdf"
    path.write_bytes(b"abc")

    assert sha256_file(path) == (
        "ba7816bf8f01cfea414140de5dae2223"
        "b00361a396177a9cb410ff61f20015ad"
    )


class _FakeDownload:
    def __init__(self) -> None:
        self.suggested_filename = "01 Einführung.pdf"
        self.cancelled = False

    def save_as(self, path: Path) -> None:
        Path(path).write_bytes(b"complete download")

    def failure(self) -> None:
        return None

    def delete(self) -> None:
        return None

    def cancel(self) -> None:
        self.cancelled = True


class _FakeDownloadInfo:
    def __init__(self, download: _FakeDownload) -> None:
        self.value = download

    def __enter__(self) -> "_FakeDownloadInfo":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class _FakePage:
    def __init__(self) -> None:
        self.download = _FakeDownload()
        self.download_starts = 0

    def expect_download(self, **_kwargs: object) -> _FakeDownloadInfo:
        self.download_starts += 1
        return _FakeDownloadInfo(self.download)

    def evaluate(self, _script: str, _url: str) -> None:
        return None


class _FakeBrowser:
    timeout_ms = 30_000

    def __init__(self, downloads_dir: Path) -> None:
        self.downloads_dir = downloads_dir
        self.page = _FakePage()
        self.closed_extra_pages = 0

    def close_extra_pages(self) -> None:
        self.closed_extra_pages += 1


def test_download_is_placed_in_remote_folder_without_partial_file(tmp_path: Path) -> None:
    downloads = tmp_path / "temporary"
    downloads.mkdir()
    course_root = tmp_path / "course"
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Vorlesung/Woche 1",
        filename="01 Einführung",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=1",
        ilias_object_id="1",
    )

    browser = _FakeBrowser(downloads)
    result = download_remote_file(
        browser,
        remote,
        course_root=course_root,
    )

    assert result.local_path == course_root / "Vorlesung" / "Woche 1" / "01 Einführung.pdf"
    assert result.local_path.read_bytes() == b"complete download"
    assert not list(course_root.rglob("*.part"))
    assert not list(downloads.iterdir())
    assert browser.closed_extra_pages == 1


def test_file_type_is_not_restricted_by_an_extension_whitelist(tmp_path: Path) -> None:
    downloads = tmp_path / "temporary"
    downloads.mkdir()
    browser = _FakeBrowser(downloads)
    browser.page.download.suggested_filename = "Quellcode.java"
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Tutorium",
        filename="Quellcode",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=2",
        ilias_object_id="2",
    )

    result = download_remote_file(browser, remote, course_root=tmp_path / "course")

    assert result.local_path.name == "Quellcode.java"


def test_same_filesystem_download_is_moved_without_second_copy(
    tmp_path: Path, monkeypatch
) -> None:
    downloads = tmp_path / "temporary"
    downloads.mkdir()
    browser = _FakeBrowser(downloads)
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Vorlesung",
        filename="Video",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=3",
        ilias_object_id="3",
    )

    def fail_if_copied(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("same-filesystem download should not be copied")

    monkeypatch.setattr(downloader_module.shutil, "copyfileobj", fail_if_copied)
    result = download_remote_file(browser, remote, course_root=tmp_path / "course")

    assert result.local_path.read_bytes() == b"complete download"
    assert browser.closed_extra_pages == 1


def test_excluded_visible_extension_never_starts_download(tmp_path: Path) -> None:
    downloads = tmp_path / "temporary"
    downloads.mkdir()
    browser = _FakeBrowser(downloads)
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Videos",
        filename="VL01.mp4",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=5",
        ilias_object_id="5",
    )

    with pytest.raises(DownloadExcluded, match="VL01.mp4"):
        download_remote_file(
            browser,
            remote,
            course_root=tmp_path / "course",
            excluded_extensions=(".mp4",),
        )

    assert browser.page.download_starts == 0
    assert not (tmp_path / "course").exists()


def test_excluded_server_filename_is_cancelled_before_saving(tmp_path: Path) -> None:
    downloads = tmp_path / "temporary"
    downloads.mkdir()
    browser = _FakeBrowser(downloads)
    browser.page.download.suggested_filename = "VL01.MP4"
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Videos",
        filename="VL01",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=6",
        ilias_object_id="6",
    )

    with pytest.raises(DownloadExcluded) as result:
        download_remote_file(
            browser,
            remote,
            course_root=tmp_path / "course",
            excluded_extensions=(".mp4",),
        )

    assert result.value.filename == "VL01.MP4"
    assert browser.page.download.cancelled
    assert not list(downloads.iterdir())
    assert not (tmp_path / "course").exists()


class _FakeResponse:
    def __init__(self, body: bytes, headers: dict[str, str], ok: bool = True) -> None:
        self._body = body
        self.headers = headers
        self.ok = ok

    def body(self) -> bytes:
        return self._body


class _FakeRequest:
    def __init__(self, response: _FakeResponse) -> None:
        self.response = response
        self.timeouts: list[object] = []

    def get(self, _url: str, **kwargs: object) -> _FakeResponse:
        self.timeouts.append(kwargs.get("timeout"))
        return self.response


class _FakeContext:
    def __init__(self, response: _FakeResponse) -> None:
        self.request = _FakeRequest(response)


class _InlinePage(_FakePage):
    """ILIAS sends images 'inline': the browser shows them, no download event."""

    def __init__(self, response: _FakeResponse) -> None:
        super().__init__()
        self.context = _FakeContext(response)

    def expect_download(self, **_kwargs: object) -> _FakeDownloadInfo:
        raise TimeoutError("no download event")


def test_inline_file_is_fetched_when_browser_only_displays_it(tmp_path: Path) -> None:
    downloads = tmp_path / "temporary"
    downloads.mkdir()
    browser = _FakeBrowser(downloads)
    browser.page = _InlinePage(
        _FakeResponse(
            b"\x89PNG image",
            {
                "content-type": "image/png",
                "content-disposition": (
                    'inline; filename="Boxplot_Testat2.png"; '
                    "filename*=UTF-8''Boxplot_Testat2.png"
                ),
            },
        )
    )
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Testate/Testat 2",
        filename="Boxplot_Testat2",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=7",
        ilias_object_id="7",
    )

    result = download_remote_file(browser, remote, course_root=tmp_path / "course")

    assert result.local_path.name == "Boxplot_Testat2.png"
    assert result.local_path.read_bytes() == b"\x89PNG image"
    assert not list(downloads.iterdir())


def test_html_page_instead_of_file_is_still_an_error(tmp_path: Path) -> None:
    downloads = tmp_path / "temporary"
    downloads.mkdir()
    browser = _FakeBrowser(downloads)
    browser.page = _InlinePage(
        _FakeResponse(b"<html>Login</html>", {"content-type": "text/html; charset=utf-8"})
    )
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Testate",
        filename="Datei",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=8",
        ilias_object_id="8",
    )

    with pytest.raises(downloader_module.DownloadError, match="nicht gestartet"):
        download_remote_file(browser, remote, course_root=tmp_path / "course")
    assert not (tmp_path / "course").exists()


def test_cross_filesystem_download_uses_safe_copy_fallback(
    tmp_path: Path, monkeypatch
) -> None:
    downloads = tmp_path / "temporary"
    downloads.mkdir()
    browser = _FakeBrowser(downloads)
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Vorlesung",
        filename="Video",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=4",
        ilias_object_id="4",
    )
    real_replace = downloader_module.os.replace

    def cross_filesystem_replace(source: str | Path, target: str | Path) -> None:
        if str(source).endswith(".download"):
            raise OSError(errno.EXDEV, "cross-device move")
        real_replace(source, target)

    monkeypatch.setattr(downloader_module.os, "replace", cross_filesystem_replace)
    result = download_remote_file(browser, remote, course_root=tmp_path / "course")

    assert result.local_path.read_bytes() == b"complete download"
    assert not list((tmp_path / "course").rglob("*.part"))
    assert browser.closed_extra_pages == 1
