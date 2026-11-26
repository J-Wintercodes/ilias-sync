import pytest

import ilias_sync.auth as auth_module
from ilias_sync.auth import (
    AuthCheck,
    AuthState,
    _choose_login_candidate,
    _is_official_mannheim_url,
    inspect_auth_state,
    open_authenticated_browser,
    try_automatic_saved_login,
    wait_for_manual_login,
)
from ilias_sync.browser import BrowserError


def test_only_official_https_mannheim_hosts_are_allowed() -> None:
    assert _is_official_mannheim_url("https://ilias.uni-mannheim.de/login")
    assert _is_official_mannheim_url("https://sso.uni-mannheim.de/login")
    assert not _is_official_mannheim_url("http://ilias.uni-mannheim.de/login")
    assert not _is_official_mannheim_url("https://uni-mannheim.de.example.org/login")


def test_unreadable_login_page_is_not_assumed_authenticated() -> None:
    class NavigatingPage:
        url = "https://ilias.uni-mannheim.de/"

        def locator(self, _selector: str) -> None:
            raise RuntimeError("document is navigating")

    check = inspect_auth_state(NavigatingPage(), "https://ilias.uni-mannheim.de/")

    assert check.state is AuthState.UNKNOWN


def test_prefers_one_ready_password_form() -> None:
    candidates = [
        {
            "label": "Anmelden",
            "safeTarget": True,
            "hasPassword": False,
            "passwordFilled": False,
        },
        {
            "label": "Anmelden",
            "safeTarget": True,
            "hasPassword": True,
            "passwordFilled": True,
        },
    ]

    assert _choose_login_candidate(candidates) == 1


def test_does_not_submit_empty_or_ambiguous_password_form() -> None:
    empty = [{
        "label": "Anmelden",
        "safeTarget": True,
        "hasPassword": True,
        "passwordFilled": False,
    }]
    ambiguous = [
        {
            "label": "Anmelden",
            "safeTarget": True,
            "hasPassword": True,
            "passwordFilled": True,
        },
        {
            "label": "Einloggen",
            "safeTarget": True,
            "hasPassword": True,
            "passwordFilled": True,
        },
    ]

    assert _choose_login_candidate(empty) is None
    assert _choose_login_candidate(ambiguous) is None


class _FakeLoginPage:
    def __init__(self, url: str, state: AuthState) -> None:
        self.url = url
        self.state = state

    def wait_for_timeout(self, _milliseconds: int) -> None:
        return None


class _FakeLoginBrowser:
    def __init__(self, pages: list[_FakeLoginPage]) -> None:
        self.pages = pages
        self.navigations = 0
        self.closed_popups = False
        self.authenticates_on_navigation = True
        self.closed = False

    @property
    def page(self) -> _FakeLoginPage:
        return self.pages[0]

    def open_pages(self) -> tuple[_FakeLoginPage, ...]:
        return tuple(self.pages)

    def navigate(self, url: str) -> None:
        self.navigations += 1
        self.page.url = url
        self.page.state = (
            AuthState.AUTHENTICATED
            if self.authenticates_on_navigation
            else AuthState.LOGIN_REQUIRED
        )

    def close_extra_pages(self) -> None:
        self.closed_popups = True
        del self.pages[1:]

    def close(self) -> None:
        self.closed = True


def test_manual_login_can_finish_in_sso_popup(monkeypatch) -> None:
    requested = "https://ilias.uni-mannheim.de/goto.php/crs/123"
    course = _FakeLoginPage(requested, AuthState.LOGIN_REQUIRED)
    popup = _FakeLoginPage(requested, AuthState.AUTHENTICATED)
    browser = _FakeLoginBrowser([course, popup])
    monkeypatch.setattr(
        auth_module,
        "inspect_auth_state",
        lambda page, _url: AuthCheck(page.state, "test"),
    )

    wait_for_manual_login(browser, requested_url=requested, timeout_seconds=1)

    assert browser.navigations == 1
    assert browser.closed_popups
    assert browser.open_pages() == (course,)


def test_failed_login_does_not_reload_course_every_second(monkeypatch) -> None:
    requested = "https://ilias.uni-mannheim.de/goto.php/crs/123"
    page = _FakeLoginPage(requested, AuthState.AUTHENTICATED)
    browser = _FakeLoginBrowser([page])
    browser.authenticates_on_navigation = False
    times = iter((0.0, 0.0, 1.0, 3.0))
    monkeypatch.setattr(auth_module, "monotonic", lambda: next(times))
    monkeypatch.setattr(
        auth_module,
        "inspect_auth_state",
        lambda observed, _url: AuthCheck(observed.state, "test"),
    )

    with pytest.raises(BrowserError, match="nicht innerhalb"):
        wait_for_manual_login(browser, requested_url=requested, timeout_seconds=2)

    assert browser.navigations == 1


def test_login_aborts_if_sso_opens_too_many_tabs(monkeypatch) -> None:
    requested = "https://ilias.uni-mannheim.de/"
    browser = _FakeLoginBrowser(
        [_FakeLoginPage(requested, AuthState.LOGIN_REQUIRED) for _ in range(7)]
    )

    with pytest.raises(BrowserError, match="Browser-Tabs"):
        wait_for_manual_login(browser, requested_url=requested, timeout_seconds=1)


def test_automatic_login_clicks_at_most_three_actions(monkeypatch) -> None:
    requested = "https://ilias.uni-mannheim.de/"
    page = _FakeLoginPage(requested, AuthState.LOGIN_REQUIRED)
    browser = _FakeLoginBrowser([page])
    clicks: list[str] = []
    monkeypatch.setattr(
        auth_module,
        "inspect_auth_state",
        lambda _page, _url: AuthCheck(AuthState.LOGIN_REQUIRED, "test"),
    )
    monkeypatch.setattr(
        auth_module,
        "_click_saved_login_action",
        lambda _page, _states: clicks.append("click") or "Anmelden",
    )

    assert not try_automatic_saved_login(browser, requested_url=requested)
    assert len(clicks) == 3


def test_sync_returns_to_headless_after_visible_login(monkeypatch, tmp_path) -> None:
    requested = "https://ilias.uni-mannheim.de/goto.php/crs/123"
    first = _FakeLoginBrowser([_FakeLoginPage(requested, AuthState.LOGIN_REQUIRED)])
    first.authenticates_on_navigation = False
    visible = _FakeLoginBrowser([_FakeLoginPage(requested, AuthState.LOGIN_REQUIRED)])
    visible.authenticates_on_navigation = False
    resumed = _FakeLoginBrowser([_FakeLoginPage(requested, AuthState.AUTHENTICATED)])
    browsers = iter((first, visible, resumed))
    starts: list[bool] = []

    def fake_new_browser(**kwargs):
        starts.append(kwargs["headless"])
        return next(browsers)

    def finish_manual_login(browser, **_kwargs):
        browser.page.state = AuthState.AUTHENTICATED

    monkeypatch.setattr(auth_module, "_new_browser", fake_new_browser)
    monkeypatch.setattr(
        auth_module,
        "_settled_auth_check",
        lambda browser, _url: AuthCheck(browser.page.state, "test"),
    )
    monkeypatch.setattr(auth_module, "try_automatic_saved_login", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(auth_module, "wait_for_manual_login", finish_manual_login)

    browser, manual = open_authenticated_browser(
        profile_dir=tmp_path / "profile",
        downloads_dir=tmp_path / "downloads",
        requested_url=requested,
        prefer_headless=True,
    )

    assert browser is resumed
    assert manual
    assert starts == [True, False, True]
    assert first.closed
    assert visible.closed
    assert not resumed.closed
    assert resumed.navigations == 1
