from pathlib import Path

import ilias_sync.browser as browser_module
from ilias_sync.browser import PersistentBrowser, bundled_browser_executable


def test_bundled_firefox_is_found(tmp_path: Path) -> None:
    executable = (
        tmp_path
        / "playwright-browsers"
        / "firefox"
        / "Nightly.app"
        / "Contents"
        / "MacOS"
        / "firefox"
    )
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"")

    assert bundled_browser_executable("firefox", bundle_root=tmp_path) == executable


def test_bundled_windows_firefox_is_found(tmp_path: Path) -> None:
    executable = tmp_path / "playwright-browsers" / "firefox" / "firefox.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"")

    assert bundled_browser_executable("firefox", bundle_root=tmp_path) == executable


def test_unbundled_browser_is_not_invented(tmp_path: Path) -> None:
    assert bundled_browser_executable("firefox", bundle_root=tmp_path) is None
    assert bundled_browser_executable("chromium", bundle_root=tmp_path) is None


def test_frozen_app_only_offers_bundled_engines(monkeypatch) -> None:
    monkeypatch.setattr(browser_module.sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        browser_module,
        "bundled_browser_executable",
        lambda engine: Path("/bundled/firefox") if engine == "firefox" else None,
    )

    assert browser_module.available_browser_engines() == ("firefox",)


class _FakePage:
    def __init__(self) -> None:
        self.closed = False

    def is_closed(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True


class _FakeContext:
    def __init__(self, pages: list[_FakePage]) -> None:
        self.pages = pages

    def new_page(self) -> _FakePage:
        page = _FakePage()
        self.pages.append(page)
        return page


def test_course_tab_stays_primary_when_sso_opens_popup(tmp_path: Path) -> None:
    course_page = _FakePage()
    popup = _FakePage()
    browser = PersistentBrowser(
        profile_dir=tmp_path / "profile",
        downloads_dir=tmp_path / "downloads",
        headless=False,
    )
    browser.context = _FakeContext([course_page, popup])  # type: ignore[assignment]
    browser._primary_page = course_page  # type: ignore[assignment]

    assert browser.page is course_page
    assert browser.open_pages() == (course_page, popup)

    browser.close_extra_pages()

    assert browser.page is course_page
    assert popup.closed
    assert browser.open_pages() == (course_page,)


def test_no_new_tab_is_created_when_cleaning_closed_browser(tmp_path: Path) -> None:
    browser = PersistentBrowser(
        profile_dir=tmp_path / "profile",
        downloads_dir=tmp_path / "downloads",
        headless=False,
    )
    context = _FakeContext([])
    browser.context = context  # type: ignore[assignment]

    browser.close_extra_pages()

    assert context.pages == []
