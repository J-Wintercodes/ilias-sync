"""Self-healing retries: only what failed is loaded again, until it works."""

import sqlite3
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

import ilias_sync.browser as browser_module
import ilias_sync.cli as cli
import ilias_sync.downloader as downloader_module
from ilias_sync.auth import AuthCheck, AuthState
from ilias_sync.browser import (
    BrowserError,
    BrowserNavigationError,
    NetworkUnavailableError,
    PersistentBrowser,
    PlaywrightError,
    PlaywrightTimeoutError,
)
from ilias_sync.crawler import discover_files, retry_failed_crawl_targets
from ilias_sync.database import SyncDatabase
from ilias_sync.downloader import (
    DownloadError,
    cleanup_stale_temp_downloads,
    download_remote_file,
    download_remote_file_with_retry,
)
from ilias_sync.models import CourseConfig, CrawlResult, DownloadedFile, FailedCrawlTarget, RemoteFile
from ilias_sync.utils import get_app_paths


HOST = "https://ilias.uni-mannheim.de"
# Captured before the autouse fixture replaces it with a no-wait stub.
_REAL_WAIT_FOR_NETWORK_READY = browser_module.wait_for_network_ready


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """Retries must never really sleep or probe the network in unit tests."""

    monkeypatch.setattr(browser_module, "_sleep", lambda _seconds: None)
    monkeypatch.setattr(downloader_module, "_sleep", lambda _seconds: None)
    monkeypatch.setattr(cli, "_sleep", lambda _seconds: None)
    monkeypatch.setattr(browser_module, "wait_for_network_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(downloader_module, "wait_for_network_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(cli, "wait_for_network_ready", lambda *_a, **_k: True)


# --------------------------------------------------------------------------- browser


class _Response:
    def __init__(self, status: int = 200) -> None:
        self.status = status


class _ScriptedPage:
    def __init__(self, script: list[object], calls: list[dict]) -> None:
        self.script = script
        self.calls = calls
        self.closed = False

    def goto(self, url: str, **kwargs: object):
        self.calls.append({"url": url, "page": self, **kwargs})
        outcome = self.script.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def is_closed(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True


class _ScriptedContext:
    def __init__(self, script: list[object], calls: list[dict]) -> None:
        self.script = script
        self.calls = calls
        self.pages: list[_ScriptedPage] = []

    def new_page(self) -> _ScriptedPage:
        page = _ScriptedPage(self.script, self.calls)
        self.pages.append(page)
        return page


def _scripted_browser(tmp_path: Path, script: list[object]) -> tuple[PersistentBrowser, list[dict]]:
    calls: list[dict] = []
    browser = PersistentBrowser(
        profile_dir=tmp_path / "profile",
        downloads_dir=tmp_path / "downloads",
        headless=True,
        timeout_ms=30_000,
    )
    context = _ScriptedContext(script, calls)
    browser.context = context  # type: ignore[assignment]
    browser._primary_page = context.new_page()  # type: ignore[assignment]
    return browser, calls


def test_navigate_retries_on_transient_timeout_and_succeeds(tmp_path: Path) -> None:
    ok = _Response(200)
    browser, calls = _scripted_browser(
        tmp_path,
        [PlaywrightTimeoutError("slow"), PlaywrightTimeoutError("slow"), ok],
    )
    notices: list[str] = []

    result = browser.navigate(f"{HOST}/goto.php/fold/1824607", on_retry=notices.append)

    assert result is ok
    assert len(calls) == 3
    # Every retry uses a fresh tab and a longer timeout for slow ILIAS folders.
    assert len({id(call["page"]) for call in calls}) == 3
    assert [call["timeout"] for call in calls] == [30_000, 45_000, 67_500]
    assert len(notices) == 2 and "lade nur diese Seite erneut" in notices[0]


def test_navigate_retries_transient_http_status(tmp_path: Path) -> None:
    browser, calls = _scripted_browser(tmp_path, [_Response(503), _Response(200)])

    assert browser.navigate(f"{HOST}/goto.php/crs/1").status == 200
    assert len(calls) == 2


def test_navigate_does_not_retry_permanent_http_status(tmp_path: Path) -> None:
    browser, calls = _scripted_browser(tmp_path, [_Response(404)])

    assert browser.navigate(f"{HOST}/goto.php/crs/1").status == 404
    assert len(calls) == 1


def test_navigate_restarts_crashed_browser(tmp_path: Path, monkeypatch) -> None:
    browser, calls = _scripted_browser(
        tmp_path,
        [PlaywrightError("Target page, context or browser has been closed"), _Response(200)],
    )
    restarts: list[bool] = []

    def fake_restart() -> None:
        restarts.append(True)
        browser._primary_page = browser.context.new_page()  # type: ignore[union-attr]

    monkeypatch.setattr(browser, "restart", fake_restart)

    assert browser.navigate(f"{HOST}/goto.php/crs/1").status == 200
    assert restarts == [True]


def test_navigate_gives_up_with_clear_error_after_max_attempts(tmp_path: Path) -> None:
    browser, calls = _scripted_browser(
        tmp_path, [PlaywrightTimeoutError("slow") for _ in range(4)]
    )

    with pytest.raises(BrowserNavigationError, match="Zeitueberschreitung"):
        browser.navigate(f"{HOST}/goto.php/fold/1", max_attempts=4)
    assert len(calls) == 4


def test_navigate_reports_network_outage(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(browser_module, "wait_for_network_ready", lambda *_a, **_k: False)
    browser, _calls = _scripted_browser(tmp_path, [PlaywrightError("NS_ERROR_UNKNOWN_HOST")])

    with pytest.raises(NetworkUnavailableError):
        browser.navigate(f"{HOST}/goto.php/crs/1")


def test_wait_for_network_ready_waits_until_host_answers(monkeypatch) -> None:
    attempts: list[tuple] = []

    class _Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    def flaky_connect(address, timeout):
        attempts.append(address)
        if len(attempts) < 3:
            raise OSError("network unreachable")
        return _Connection()

    monkeypatch.setattr(browser_module.socket, "create_connection", flaky_connect)
    messages: list[str] = []

    assert _REAL_WAIT_FOR_NETWORK_READY(
        f"{HOST}/goto.php/crs/1", max_wait_seconds=60, on_wait=messages.append
    )
    assert attempts[0] == ("ilias.uni-mannheim.de", 443)
    assert len(attempts) == 3
    assert len(messages) == 1 and "Warte auf Netzwerkverbindung" in messages[0]


# --------------------------------------------------------------------------- crawler


def _file_link(ref_id: int, name: str) -> dict[str, str]:
    return {
        "text": name,
        "href": f"{HOST}/ilias.php?cmd=sendfile&cmdClass=ilObjFileGUI&ref_id={ref_id}&v=1",
    }


class _Locator:
    def __init__(self, browser) -> None:
        self.browser = browser

    def evaluate_all(self, _script: str):
        return self.browser.links_by_url[self.browser.current_url]


class _CrawlPage:
    def __init__(self, browser) -> None:
        self.browser = browser

    def locator(self, _selector: str) -> _Locator:
        return _Locator(self.browser)


class _FlakyCrawlBrowser:
    """Fails each URL in *failures* the given number of times, then works."""

    def __init__(self, root_url: str, links_by_url, failures: dict[str, int]) -> None:
        self.current_url = root_url
        self.links_by_url = links_by_url
        self.failures = dict(failures)
        self.navigations: list[str] = []
        self.page = _CrawlPage(self)

    def navigate(self, url: str) -> None:
        self.navigations.append(url)
        if self.failures.get(url, 0) > 0:
            self.failures[url] -= 1
            raise BrowserNavigationError(f"Zeitueberschreitung beim Oeffnen von {url}")
        self.current_url = url

    def close_extra_pages(self) -> None:
        return None


def test_crawler_preserves_files_when_single_subfolder_fails_and_retries_only_failed_subfolder() -> None:
    root = f"{HOST}/goto.php/crs/1"
    folders = {name: f"{HOST}/goto.php/fold/{index}" for index, name in enumerate("ABCD", start=10)}
    testat3 = f"{HOST}/goto.php/fold/1824607"
    links = {
        root: [{"text": name, "href": url} for name, url in folders.items()],
        folders["A"]: [_file_link(101, "VL01.pdf")],
        folders["B"]: [_file_link(201, "Blatt01.pdf")],
        folders["C"]: [{"text": "Testat 3", "href": testat3}, _file_link(301, "Info.pdf")],
        testat3: [_file_link(401, "Boxplot_Testat3.png"), _file_link(402, "Verteilung_Testat3.png")],
        folders["D"]: [_file_link(501, "Klausur.pdf")],
    }
    browser = _FlakyCrawlBrowser(root, links, failures={testat3: 1})
    course = CourseConfig(name="Kurs", url=root, target_folder="Kurs")

    first = discover_files(browser, course, root_already_loaded=True)

    assert [item.filename for item in first.files] == [
        "VL01.pdf",
        "Blatt01.pdf",
        "Info.pdf",
        "Klausur.pdf",
    ]
    assert [(t.kind, t.url, t.path_parts, t.depth) for t in first.failed_targets] == [
        ("folder", testat3, ("C", "Testat 3"), 2)
    ]
    assert first.failed_targets[0].error

    browser.navigations.clear()
    second = retry_failed_crawl_targets(browser, course, first.failed_targets)

    assert browser.navigations == [testat3]  # nothing healthy is crawled again
    assert [(f.remote_path, f.filename) for f in second.files] == [
        ("C/Testat 3", "Boxplot_Testat3.png"),
        ("C/Testat 3", "Verteilung_Testat3.png"),
    ]
    assert second.failed_targets == ()


def test_targeted_retry_never_climbs_up_breadcrumb_links_to_healthy_parents() -> None:
    """Real ILIAS folder pages link back to their parent (breadcrumbs)."""

    root = f"{HOST}/goto.php/crs/1"
    testate = f"{HOST}/goto.php/fold/1813153"
    testat1 = f"{HOST}/goto.php/fold/1813158"
    testat2 = f"{HOST}/goto.php/fold/1824607"
    breadcrumbs = [{"text": "Testate", "href": testate}]
    links = {
        root: [{"text": "Testate", "href": testate}, {"text": "Info", "href": f"{HOST}/goto.php/fold/9"}],
        f"{HOST}/goto.php/fold/9": [_file_link(900, "Info.pdf")],
        testate: [*breadcrumbs, {"text": "Testat 1", "href": testat1}, {"text": "Testat 2", "href": testat2}],
        testat1: [*breadcrumbs, {"text": "Testat 1", "href": testat1}, _file_link(101, "Testat1.pdf")],
        testat2: [
            *breadcrumbs,
            {"text": "Testat 2", "href": testat2},
            {"text": "Testat 1", "href": testat1},  # cross link to a healthy sibling
            {"text": "Info", "href": f"{HOST}/goto.php/fold/9"},
            _file_link(201, "Boxplot"),
        ],
    }
    browser = _FlakyCrawlBrowser(root, links, failures={testat2: 1})
    course = CourseConfig(name="Kurs", url=root, target_folder="Kurs")

    first = discover_files(browser, course, root_already_loaded=True)
    assert [t.ancestor_ids for t in first.failed_targets] == [("1813153",)]

    browser.navigations.clear()
    second = retry_failed_crawl_targets(
        browser,
        course,
        first.failed_targets,
        known_container_ids=set(first.container_ids),
    )

    assert browser.navigations == [testat2]
    assert [(f.remote_path, f.filename) for f in second.files] == [("Testate/Testat 2", "Boxplot")]

    # Even without the container list, ancestors alone keep the path correct.
    browser = _FlakyCrawlBrowser(root, links, failures={})
    third = retry_failed_crawl_targets(browser, course, first.failed_targets)
    assert testate not in browser.navigations
    assert all(f.remote_path.startswith("Testate/Testat 2") or f.remote_path in {"Testate/Testat 1", "Info"}
               for f in third.files)


def test_failing_assignment_does_not_skip_following_assignments() -> None:
    root = f"{HOST}/goto.php/fold/1"
    exercise = f"{HOST}/goto.php/exc/77"
    base = f"{HOST}/ilias.php?baseClass=ilexercisehandlergui&ref_id=77"
    assignment = lambda number: f"{base}&cmdClass=ilAssignmentPresentationGUI&ass_id={number}"  # noqa: E731
    download = lambda number: {  # noqa: E731
        "text": "Download",
        "href": f"{base}&cmdClass=ilexsubmissiongui&cmd=downloadFile&ass_id={number}&file=P{number}.pdf",
    }
    links = {
        root: [{"text": "Projektblätter", "href": exercise}],
        exercise: [{"text": f"P0{n}", "href": assignment(n)} for n in (5, 6, 7)],
        assignment(5): [download(5)],
        assignment(6): [download(6)],
        assignment(7): [download(7)],
    }
    browser = _FlakyCrawlBrowser(root, links, failures={assignment(5): 1})
    course = CourseConfig(name="Kurs", url=root, target_folder="Kurs")

    first = discover_files(browser, course, root_already_loaded=True)

    assert [f.filename for f in first.files] == ["P6.pdf", "P7.pdf"]
    assert [(t.kind, t.assignment_id, t.name) for t in first.failed_targets] == [
        ("assignment", "5", "P05")
    ]

    browser.navigations.clear()
    second = retry_failed_crawl_targets(browser, course, first.failed_targets)

    assert browser.navigations == [assignment(5)]
    assert [(f.remote_path, f.filename) for f in second.files] == [("Projektblätter/P05", "P5.pdf")]


def test_network_outage_queues_remaining_folders_without_waiting_for_each() -> None:
    root = f"{HOST}/goto.php/crs/1"
    urls = [f"{HOST}/goto.php/fold/{n}" for n in range(1, 6)]
    links = {root: [{"text": f"F{n}", "href": url} for n, url in enumerate(urls, start=1)]}

    class _OfflineBrowser(_FlakyCrawlBrowser):
        def navigate(self, url: str) -> None:
            self.navigations.append(url)
            raise NetworkUnavailableError("Keine Netzwerkverbindung")

    browser = _OfflineBrowser(root, links, failures={})
    result = discover_files(browser, CourseConfig("Kurs", root, "Kurs"), root_already_loaded=True)

    assert browser.navigations == [urls[0]]
    assert [t.url for t in result.failed_targets] == urls


# --------------------------------------------------------------------------- downloader


class _NoDownloadEventPage:
    def __init__(self, response) -> None:
        self.context = type("Ctx", (), {"request": type("Req", (), {"get": lambda _s, _u, **_k: response})()})()
        self.expect_download_calls = 0

    def expect_download(self, **_kwargs):
        self.expect_download_calls += 1
        raise AssertionError("inline media must not wait for a download event")

    def evaluate(self, *_args) -> None:
        raise AssertionError("inline media must not click a download link")


class _InlineResponse:
    ok = True
    status = 200
    headers = {
        "content-type": "image/png",
        "content-disposition": 'inline; filename="Boxplot_Testat3.png"',
    }

    def body(self) -> bytes:
        return b"\x89PNG data"


class _DownloadBrowser:
    timeout_ms = 30_000

    def __init__(self, downloads_dir: Path, page) -> None:
        self.downloads_dir = downloads_dir
        self.page = page
        self.navigations: list[str] = []

    def close_extra_pages(self) -> None:
        return None

    def navigate(self, url: str) -> None:
        self.navigations.append(url)


def test_downloader_fast_inline_png_skips_30s_expect_download_timeout(tmp_path: Path) -> None:
    downloads = tmp_path / "tmp"
    downloads.mkdir()
    page = _NoDownloadEventPage(_InlineResponse())
    browser = _DownloadBrowser(downloads, page)
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Testate/Testat 3",
        filename="Boxplot_Testat3.png",
        download_url=f"{HOST}/ilias.php?cmd=sendfile&ref_id=9",
        ilias_object_id="9",
    )

    started = time.monotonic()
    result = download_remote_file(browser, remote, course_root=tmp_path / "course")

    assert time.monotonic() - started < 2
    assert page.expect_download_calls == 0
    assert result.local_path == tmp_path / "course" / "Testate" / "Testat 3" / "Boxplot_Testat3.png"
    assert result.local_path.read_bytes() == b"\x89PNG data"


def test_download_retry_reloads_only_the_failed_file(tmp_path: Path) -> None:
    remote = RemoteFile("Kurs", "Ordner", "Blatt.pdf", f"{HOST}/x", "1")
    calls: list[RemoteFile] = []
    expected = DownloadedFile("Blatt.pdf", tmp_path / "Blatt.pdf", 3, "abc")

    def flaky(_browser, item, **_kwargs):
        calls.append(item)
        if len(calls) < 3:
            raise DownloadError("Download konnte nicht gestartet werden (TimeoutError)")
        return expected

    browser = _DownloadBrowser(tmp_path, page=None)
    notices: list[str] = []
    result = download_remote_file_with_retry(
        browser,
        remote,
        max_attempts=3,
        on_retry=notices.append,
        download=flaky,
        home_url=f"{HOST}/goto.php/crs/1",
        course_root=tmp_path,
    )

    assert result is expected
    assert calls == [remote, remote, remote]
    assert browser.navigations == [f"{HOST}/goto.php/crs/1"] * 2
    assert len(notices) == 2


def test_download_retry_gives_up_after_max_attempts(tmp_path: Path) -> None:
    def broken(*_args, **_kwargs):
        raise DownloadError("kaputt")

    with pytest.raises(DownloadError, match="kaputt"):
        download_remote_file_with_retry(
            _DownloadBrowser(tmp_path, None),
            RemoteFile("Kurs", "", "a.pdf", f"{HOST}/a", "1"),
            max_attempts=2,
            download=broken,
            course_root=tmp_path,
        )


def test_cleanup_removes_only_stale_temp_downloads(tmp_path: Path) -> None:
    stale = tmp_path / "6b474062-e085-4666-8788-efdcb5a72f21"
    stale.write_bytes(b"x" * 10)
    fresh = tmp_path / "fresh.download"
    fresh.write_bytes(b"y")
    old = time.time() - 7200
    import os

    os.utime(stale, (old, old))

    assert cleanup_stale_temp_downloads(tmp_path) == 1
    assert not stale.exists()
    assert fresh.exists()


# --------------------------------------------------------------------------- database


def test_start_run_closes_orphaned_running_rows(tmp_path: Path) -> None:
    with SyncDatabase(tmp_path / "sync.db") as database:
        orphan = database.start_run()
        current = database.start_run()
    connection = sqlite3.connect(tmp_path / "sync.db")
    rows = dict(connection.execute("SELECT id, status FROM sync_runs").fetchall())
    connection.close()

    assert rows[orphan] == "aborted"
    assert rows[current] == "running"


# --------------------------------------------------------------------------- end-to-end CLI


runner = CliRunner()


def _write_two_course_config(tmp_path: Path) -> tuple[Path, Path]:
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
    return config_path, drive


class _CliBrowser:
    page = object()
    context = object()

    def __init__(self) -> None:
        self.navigations: list[str] = []

    def navigate(self, url: str):
        self.navigations.append(url)
        return None

    def close(self) -> None:
        return None


def _remote(course: str, ref: int, name: str, path: str = "Ordner") -> RemoteFile:
    return RemoteFile(course, path, name, f"https://ilias.example.edu/file/{ref}", str(ref), "1")


def _fake_download(failures: dict[str, int], calls: list[str]):
    def download(_browser, remote, *, course_root, **_kwargs):
        calls.append(remote.filename)
        if failures.get(remote.filename, 0) > 0:
            failures[remote.filename] -= 1
            raise DownloadError("Download konnte nicht gestartet werden (TimeoutError)")
        target = course_root / remote.remote_path / remote.filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"data")
        return DownloadedFile(remote.filename, target, 4, f"hash-{remote.filename}")

    return download


def test_sync_cli_targeted_retry_loop_recovers_failed_folder_and_failed_file_without_recrawling_healthy_courses(
    tmp_path: Path, monkeypatch
) -> None:
    config_path, drive = _write_two_course_config(tmp_path)
    paths = get_app_paths(tmp_path / "home")
    monkeypatch.setattr(cli, "get_app_paths", lambda: paths)
    browser = _CliBrowser()
    monkeypatch.setattr(cli, "_open_session", lambda *_a, **_k: browser)
    monkeypatch.setattr(
        cli, "inspect_auth_state", lambda *_a, **_k: AuthCheck(AuthState.AUTHENTICATED, "test")
    )
    failed_folder = FailedCrawlTarget(
        kind="folder",
        name="Testat 3",
        url="https://ilias.example.edu/goto.php/fold/1824607",
        path_parts=("Testate", "Testat 3"),
        depth=2,
        error="Zeitueberschreitung beim Oeffnen von …/fold/1824607",
        ilias_object_id="1824607",
    )
    crawled: list[str] = []

    def discover(_browser, course, **_kwargs):
        crawled.append(course.name)
        if course.name == "Kurs A":
            return CrawlResult((_remote("Kurs A", 1, "a.pdf"),), ("Ordner",), 2)
        return CrawlResult(
            (_remote("Kurs B", 2, "b1.pdf"),), ("Ordner", "Testate"), 25, (failed_folder,)
        )

    retried: list[tuple[str, tuple]] = []

    def retry_targets(_browser, course, targets, **_kwargs):
        retried.append((course.name, tuple(targets)))
        return CrawlResult((_remote("Kurs B", 3, "Boxplot_Testat3.png", "Testate/Testat 3"),), (), 1)

    download_calls: list[str] = []
    monkeypatch.setattr(cli, "discover_files", discover)
    monkeypatch.setattr(cli, "retry_failed_crawl_targets", retry_targets)
    # b1.pdf fails all three immediate attempts and is reloaded in round 1.
    monkeypatch.setattr(cli, "download_remote_file", _fake_download({"b1.pdf": 3}, download_calls))

    result = runner.invoke(cli.app, ["--config", str(config_path), "sync"])

    assert result.exit_code == 0, result.output
    assert crawled == ["Kurs A", "Kurs B"]  # healthy courses are never crawled again
    assert retried == [("Kurs B", (failed_folder,))]  # only the one broken folder
    assert download_calls.count("a.pdf") == 1
    assert download_calls.count("b1.pdf") == 4
    assert download_calls.count("Boxplot_Testat3.png") == 1
    assert "Nachlade-Runde 1" in result.output
    assert "Fehler" not in result.output.split("Ergebnis:")[1]
    assert "3 neue Dateien" in result.output
    assert (drive / "Kurs B" / "Testate" / "Testat 3" / "Boxplot_Testat3.png").is_file()
    with sqlite3.connect(paths.database) as connection:
        status, errors = connection.execute(
            "SELECT status, errors FROM sync_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        error_rows = connection.execute("SELECT COUNT(*) FROM sync_errors").fetchone()[0]
    assert (status, errors, error_rows) == ("success", 0, 0)


def test_sync_reports_only_units_that_still_fail_after_all_rounds(
    tmp_path: Path, monkeypatch
) -> None:
    config_path, _drive = _write_two_course_config(tmp_path)
    paths = get_app_paths(tmp_path / "home")
    monkeypatch.setattr(cli, "get_app_paths", lambda: paths)
    monkeypatch.setattr(cli, "_open_session", lambda *_a, **_k: _CliBrowser())
    monkeypatch.setattr(
        cli, "inspect_auth_state", lambda *_a, **_k: AuthCheck(AuthState.AUTHENTICATED, "test")
    )
    broken = FailedCrawlTarget("folder", "Kaputt", "https://ilias.example.edu/goto.php/fold/9", ("Kaputt",), 1, "HTTP 500")
    monkeypatch.setattr(
        cli,
        "discover_files",
        lambda _b, course, **_k: CrawlResult(
            (_remote(course.name, 1 if course.name == "Kurs A" else 2, "x.pdf"),),
            (),
            1,
            (broken,) if course.name == "Kurs B" else (),
        ),
    )
    rounds: list[int] = []

    def still_broken(_browser, _course, targets, **_kwargs):
        rounds.append(1)
        return CrawlResult((), (), 1, tuple(targets))

    monkeypatch.setattr(cli, "retry_failed_crawl_targets", still_broken)
    monkeypatch.setattr(cli, "download_remote_file", _fake_download({}, []))

    result = runner.invoke(cli.app, ["--config", str(config_path), "sync", "--max-retries", "3"])

    assert result.exit_code == 1
    assert len(rounds) == 3
    assert "1 Fehler" in result.output
    assert "2 neue Dateien" in result.output  # healthy files were still saved
    with sqlite3.connect(paths.database) as connection:
        messages = [row[0] for row in connection.execute("SELECT message FROM sync_errors")]
    assert messages == ["Ordner 'Kaputt': HTTP 500"]


def test_sync_waits_out_offline_start_and_then_syncs_everything(
    tmp_path: Path, monkeypatch
) -> None:
    config_path, _drive = _write_two_course_config(tmp_path)
    paths = get_app_paths(tmp_path / "home")
    monkeypatch.setattr(cli, "get_app_paths", lambda: paths)
    sessions: list[int] = []

    def open_session(*_args, **_kwargs):
        sessions.append(1)
        if len(sessions) == 1:
            raise NetworkUnavailableError("Keine Netzwerkverbindung zu ilias.example.edu")
        return _CliBrowser()

    monkeypatch.setattr(cli, "_open_session", open_session)
    monkeypatch.setattr(
        cli, "inspect_auth_state", lambda *_a, **_k: AuthCheck(AuthState.AUTHENTICATED, "test")
    )
    crawled: list[str] = []

    def discover(_browser, course, **_kwargs):
        crawled.append(course.name)
        return CrawlResult((_remote(course.name, len(crawled), "f.pdf"),), (), 1)

    monkeypatch.setattr(cli, "discover_files", discover)
    monkeypatch.setattr(cli, "download_remote_file", _fake_download({}, []))

    result = runner.invoke(cli.app, ["--config", str(config_path), "sync"])

    assert result.exit_code == 0, result.output
    # Kurs B was not hammered while offline; both courses were loaded once.
    assert crawled == ["Kurs A", "Kurs B"]
    assert len(sessions) == 2
    assert "2 zunächst fehlgeschlagene Elemente automatisch nachgeladen" in result.output


def test_sync_does_not_retry_when_manual_login_was_not_completed(
    tmp_path: Path, monkeypatch
) -> None:
    config_path, _drive = _write_two_course_config(tmp_path)
    paths = get_app_paths(tmp_path / "home")
    monkeypatch.setattr(cli, "get_app_paths", lambda: paths)
    sessions: list[int] = []

    def open_session(*_args, **_kwargs):
        sessions.append(1)
        raise BrowserError("Manuelle Anmeldung wurde nicht innerhalb von 600 Sekunden erkannt")

    monkeypatch.setattr(cli, "_open_session", open_session)

    result = runner.invoke(cli.app, ["--config", str(config_path), "sync"])

    assert result.exit_code == 1
    assert sessions == [1]  # no login window spam through retry rounds
    assert "Synchronisation konnte nicht gestartet werden" in result.output
    assert "1 Fehler" in result.output


def test_sync_renews_expired_session_mid_run(tmp_path: Path, monkeypatch) -> None:
    config_path, _drive = _write_two_course_config(tmp_path)
    paths = get_app_paths(tmp_path / "home")
    monkeypatch.setattr(cli, "get_app_paths", lambda: paths)
    sessions: list[int] = []

    def open_session(*_args, **_kwargs):
        sessions.append(1)
        return _CliBrowser()

    monkeypatch.setattr(cli, "_open_session", open_session)
    checks = iter(
        [
            AuthState.AUTHENTICATED,  # Kurs A root
            AuthState.AUTHENTICATED,  # Kurs A after crawl
            AuthState.LOGIN_REQUIRED,  # Kurs B root: session expired
            AuthState.AUTHENTICATED,  # after automatic renewal
            AuthState.AUTHENTICATED,  # Kurs B after crawl
        ]
    )
    monkeypatch.setattr(cli, "inspect_auth_state", lambda *_a, **_k: AuthCheck(next(checks), "t"))
    monkeypatch.setattr(
        cli,
        "discover_files",
        lambda _b, course, **_k: CrawlResult((_remote(course.name, len(course.name), "f.pdf"),), (), 1),
    )
    monkeypatch.setattr(cli, "download_remote_file", _fake_download({}, []))

    result = runner.invoke(cli.app, ["--config", str(config_path), "sync"])

    assert result.exit_code == 0, result.output
    assert len(sessions) == 2
    assert "melde erneut an" in result.output
