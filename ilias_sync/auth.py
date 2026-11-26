"""Conservative session detection and manual-login workflow."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from time import monotonic
from typing import Callable
from urllib.parse import parse_qsl, urlsplit

from ilias_sync.browser import BrowserError, PersistentBrowser
from ilias_sync.selectors import SELECTORS


class AuthState(StrEnum):
    AUTHENTICATED = "authenticated"
    LOGIN_REQUIRED = "login_required"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class AuthCheck:
    state: AuthState
    reason: str


_AUTH_URL_TERM = re.compile(
    r"(?:^|[/_.-])(login|signin|sign-in|sso|saml|shib(?:boleth)?|oauth|authorize|idp)(?:$|[/_.-])",
    re.IGNORECASE,
)
_AUTH_QUERY_TERM = re.compile(r"(?:login|auth|saml|shib|oauth|signin)", re.IGNORECASE)
_AUTH_ACTION_TEXT = re.compile(
    r"^(?:login|log in|sign in|anmelden|einloggen|zur anmeldung|"
    r"mit [^\n]{1,80} anmelden)$",
    re.IGNORECASE,
)
_MAX_LOGIN_TABS = 6
_MAX_AUTOMATIC_LOGIN_ACTIONS = 3
_MAX_LOGIN_VERIFICATIONS = 8


def _check_login_tab_count(pages: tuple[object, ...]) -> None:
    if len(pages) > _MAX_LOGIN_TABS:
        raise BrowserError(
            "Die Anmeldung hat ungewöhnlich viele Browser-Tabs geöffnet. "
            "Der Vorgang wurde zum Schutz des Macs beendet."
        )


def inspect_auth_state(page: object, requested_url: str) -> AuthCheck:
    """Use generic browser signals only; no ILIAS DOM assumptions are made."""

    try:
        current_url = str(getattr(page, "url"))
        current = urlsplit(current_url)
        requested = urlsplit(requested_url)
    except (TypeError, ValueError):
        return AuthCheck(AuthState.UNKNOWN, "URL konnte nicht ausgewertet werden")

    if current.scheme not in {"http", "https"} or not current.hostname:
        return AuthCheck(AuthState.UNKNOWN, "Browser hat noch keine Web-Seite geladen")

    try:
        password_count = page.locator(SELECTORS.password_input).count()  # type: ignore[attr-defined]
    except Exception:
        return AuthCheck(AuthState.UNKNOWN, "Login-Felder konnten noch nicht geprüft werden")
    if password_count:
        return AuthCheck(AuthState.LOGIN_REQUIRED, "Passwortfeld sichtbar")

    try:
        action_labels = page.locator(SELECTORS.auth_action_candidates).evaluate_all(  # type: ignore[attr-defined]
            """
            (elements) => elements
              .filter((element) => {
                const style = window.getComputedStyle(element);
                const rect = element.getBoundingClientRect();
                return style.visibility !== 'hidden' && style.display !== 'none' &&
                  rect.width > 0 && rect.height > 0;
              })
              .map((element) =>
                element.innerText || element.value ||
                element.getAttribute('aria-label') || element.getAttribute('title') || ''
              )
            """
        )
    except Exception:
        return AuthCheck(AuthState.UNKNOWN, "Login-Aktionen konnten noch nicht geprüft werden")
    if any(_AUTH_ACTION_TEXT.fullmatch(str(label).strip()) for label in action_labels):
        return AuthCheck(AuthState.LOGIN_REQUIRED, "sichtbare Login-Aktion erkannt")

    if requested.hostname and current.hostname.casefold() != requested.hostname.casefold():
        return AuthCheck(AuthState.LOGIN_REQUIRED, "Weiterleitung zu einer anderen Domain")

    path = current.path.rstrip("/")
    if _AUTH_URL_TERM.search(path):
        return AuthCheck(AuthState.LOGIN_REQUIRED, "Login-/SSO-Pfad erkannt")

    try:
        query_items = parse_qsl(current.query, keep_blank_values=True)
    except ValueError:
        query_items = []
    if any(
        _AUTH_QUERY_TERM.search(key) or _AUTH_QUERY_TERM.search(value)
        for key, value in query_items
    ):
        return AuthCheck(AuthState.LOGIN_REQUIRED, "Login-/SSO-Parameter erkannt")

    return AuthCheck(AuthState.AUTHENTICATED, "gleiche Domain ohne Login-Signal")


def _is_official_mannheim_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    hostname = (parsed.hostname or "").casefold()
    return (
        parsed.scheme == "https"
        and (hostname == "uni-mannheim.de" or hostname.endswith(".uni-mannheim.de"))
    )


def _choose_login_candidate(candidates: list[dict[str, object]]) -> int | None:
    matching: list[tuple[int, dict[str, object]]] = []
    for index, candidate in enumerate(candidates):
        label = str(candidate.get("label", "")).strip()
        if bool(candidate.get("safeTarget")) and _AUTH_ACTION_TEXT.fullmatch(label):
            matching.append((index, candidate))

    password_forms = [item for item in matching if bool(item[1].get("hasPassword"))]
    if password_forms:
        ready = [item for item in password_forms if bool(item[1].get("passwordFilled"))]
        return ready[0][0] if len(ready) == 1 else None

    return matching[0][0] if len(matching) == 1 else None


def _click_saved_login_action(
    page: object,
    clicked_states: set[tuple[str, str]],
) -> str | None:
    """Click one unambiguous official login action without reading credentials."""

    candidates = page.locator(SELECTORS.auth_action_candidates)  # type: ignore[attr-defined]
    details: list[dict[str, object]] = candidates.evaluate_all(
        """
        (elements, passwordSelector) => elements.map((element) => {
            const style = window.getComputedStyle(element);
            const rect = element.getBoundingClientRect();
            const visible = style.visibility !== 'hidden' && style.display !== 'none' &&
              rect.width > 0 && rect.height > 0 && !element.disabled;
            const form = element.form || element.closest('form');
            const password = form ? form.querySelector(passwordSelector) : null;
            const destination = (form && form.action) || element.href || window.location.href;
            let safeTarget = false;
            try {
              const target = new URL(destination, window.location.href);
              const hostname = target.hostname.toLowerCase();
              safeTarget = visible && target.protocol === 'https:' &&
                (hostname === 'uni-mannheim.de' || hostname.endsWith('.uni-mannheim.de'));
            } catch (_error) {
              safeTarget = false;
            }
            return {
              label: element.innerText || element.value ||
                element.getAttribute('aria-label') || element.getAttribute('title') || '',
              safeTarget,
              hasPassword: Boolean(password),
              passwordFilled: Boolean(password && password.value.length > 0)
            };
          })
        """,
        SELECTORS.password_input,
    )
    index = _choose_login_candidate(details)
    if index is None:
        return None
    label = str(details[index].get("label", "")).strip()
    state = (str(getattr(page, "url")), label.casefold())
    if state in clicked_states:
        return None
    clicked_states.add(state)
    candidates.nth(index).click(timeout=3_000)
    return label


def try_automatic_saved_login(
    browser: PersistentBrowser,
    *,
    requested_url: str,
    timeout_seconds: int = 10,
) -> bool:
    """Submit an already browser-filled Mannheim login; never read its values."""

    if not _is_official_mannheim_url(requested_url):
        return False
    deadline = monotonic() + timeout_seconds
    clicked_states: set[tuple[str, str]] = set()
    verified_pages: set[tuple[int, str]] = set()
    action_count = 0
    while monotonic() < deadline:
        pages = browser.open_pages()
        if not pages:
            return False
        _check_login_tab_count(pages)
        page = pages[-1]
        if not _is_official_mannheim_url(str(page.url)):
            # A newly opened SSO popup may still be at about:blank. Give it a
            # moment to load, but never click controls on a foreign origin.
            if str(page.url) == "about:blank":
                page.wait_for_timeout(500)
                continue
            return False

        check = inspect_auth_state(page, requested_url)
        verification_key = (id(page), str(page.url))
        if check.state is not AuthState.AUTHENTICATED:
            verified_pages.discard(verification_key)
        if check.state is AuthState.AUTHENTICATED and verification_key not in verified_pages:
            verified_pages.add(verification_key)
            browser.navigate(requested_url)
            if inspect_auth_state(browser.page, requested_url).state is AuthState.AUTHENTICATED:
                browser.close_extra_pages()
                return True

        try:
            if action_count >= _MAX_AUTOMATIC_LOGIN_ACTIONS:
                return False
            label = _click_saved_login_action(page, clicked_states)
            if label is not None:
                action_count += 1
                page.wait_for_timeout(1_000)
                continue
        except Exception:
            return False
        page.wait_for_timeout(500)
    return False


def _new_browser(
    *,
    profile_dir: Path,
    downloads_dir: Path,
    headless: bool,
    browser_engine: str,
    remember_browser_login: bool,
) -> PersistentBrowser:
    return PersistentBrowser(
        profile_dir=profile_dir,
        downloads_dir=downloads_dir,
        headless=headless,
        browser_engine=browser_engine,
        remember_browser_login=remember_browser_login,
    ).start()


def _settled_auth_check(browser: PersistentBrowser, requested_url: str) -> AuthCheck:
    """Allow a navigation and its login controls to settle before deciding."""

    check = inspect_auth_state(browser.page, requested_url)
    if check.state is AuthState.AUTHENTICATED:
        return check
    for _ in range(5):
        try:
            browser.page.wait_for_timeout(500)
        except Exception:
            break
        check = inspect_auth_state(browser.page, requested_url)
        if check.state is AuthState.AUTHENTICATED:
            return check
    return check


def _resume_headless_session(
    browser: PersistentBrowser,
    *,
    profile_dir: Path,
    downloads_dir: Path,
    requested_url: str,
    browser_engine: str,
    remember_browser_login: bool,
) -> PersistentBrowser:
    """Show the browser for login only, then resume the job in the background."""

    browser.close()
    background = _new_browser(
        profile_dir=profile_dir / browser_engine,
        downloads_dir=downloads_dir,
        headless=True,
        browser_engine=browser_engine,
        remember_browser_login=remember_browser_login,
    )
    try:
        background.navigate(requested_url)
        if _settled_auth_check(background, requested_url).state is not AuthState.AUTHENTICATED:
            raise BrowserError(
                "Die Anmeldung wurde erkannt, aber die Sitzung ließ sich im "
                "Hintergrund nicht wiederherstellen. Bitte erneut anmelden."
            )
        background.close_extra_pages()
        return background
    except Exception:
        background.close()
        raise


def _bring_browser_to_front() -> None:
    import sys
    if sys.platform != "win32":
        return
    try:
        import ctypes

        from ilias_sync import winapi

        # Eigene WinDLL-Instanz mit 64-Bit-sicheren Signaturen (HWND statt c_int)
        user32 = winapi.user32()

        def enum_handler(hwnd: int, _: int) -> bool:
            if user32.IsWindowVisible(hwnd):
                length = user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buff = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, buff, length + 1)
                    title = buff.value.lower()
                    if any(term in title for term in ("ilias", "firefox", "anmeldung", "login", "shibboleth", "mannheim")):
                        user32.ShowWindow(hwnd, winapi.SW_RESTORE)
                        user32.SetForegroundWindow(hwnd)
            return True
        proc = winapi.wndenumproc()(enum_handler)
        user32.EnumWindows(proc, 0)
    except Exception:
        pass


def wait_for_manual_login(
    browser: PersistentBrowser,
    *,
    requested_url: str,
    timeout_seconds: int,
) -> None:
    """Wait until the SSO flow returns to the requested course's domain."""

    _bring_browser_to_front()
    deadline = monotonic() + timeout_seconds
    verified_pages: set[tuple[int, str]] = set()
    previous_page_ids: set[int] = set()
    verification_count = 0
    loop_count = 0
    while monotonic() < deadline:
        loop_count += 1
        if loop_count <= 3:
            _bring_browser_to_front()
        pages = browser.open_pages()
        if not pages:
            raise BrowserError("Das Browserfenster wurde vor Abschluss der Anmeldung geschlossen")
        _check_login_tab_count(pages)
        current_page_ids = {id(page) for page in pages}
        should_verify = bool(previous_page_ids - current_page_ids)
        for page in reversed(pages):
            check = inspect_auth_state(page, requested_url)
            key = (id(page), str(page.url))
            if check.state is not AuthState.AUTHENTICATED:
                verified_pages.discard(key)
            if check.state is AuthState.AUTHENTICATED and key not in verified_pages:
                verified_pages.add(key)
                should_verify = True
                break
        if should_verify:
            verification_count += 1
            if verification_count > _MAX_LOGIN_VERIFICATIONS:
                raise BrowserError(
                    "Die Anmeldung hat wiederholt zur Kursseite umgeleitet, "
                    "ohne eine gültige Sitzung herzustellen."
                )
            # SSO can complete in a popup or close that popup after setting the
            # session cookie. Check the original course tab once per page state.
            browser.navigate(requested_url)
            verified = inspect_auth_state(browser.page, requested_url)
            if verified.state is AuthState.AUTHENTICATED:
                browser.close_extra_pages()
                return
        previous_page_ids = current_page_ids
        browser.page.wait_for_timeout(1_000)
    raise BrowserError(
        f"Manuelle Anmeldung wurde nicht innerhalb von {timeout_seconds} Sekunden erkannt"
    )


def open_authenticated_browser(
    *,
    profile_dir: Path,
    downloads_dir: Path,
    requested_url: str,
    prefer_headless: bool,
    browser_engine: str = "chromium",
    remember_browser_login: bool = False,
    auto_submit_saved_login: bool = False,
    timeout_seconds: int = 600,
    on_manual_login: Callable[[], None] | None = None,
) -> tuple[PersistentBrowser, bool]:
    """Return an authenticated browser and whether manual login was required."""

    browser = _new_browser(
        profile_dir=profile_dir / browser_engine,
        downloads_dir=downloads_dir,
        headless=prefer_headless,
        browser_engine=browser_engine,
        remember_browser_login=remember_browser_login,
    )
    try:
        browser.navigate(requested_url)
        check = _settled_auth_check(browser, requested_url)
        if check.state is AuthState.AUTHENTICATED:
            browser.close_extra_pages()
            return browser, False

        if auto_submit_saved_login and try_automatic_saved_login(
            browser, requested_url=requested_url
        ):
            return browser, False

        if prefer_headless and _settled_auth_check(browser, requested_url).state is AuthState.AUTHENTICATED:
            browser.close_extra_pages()
            return browser, False

        if prefer_headless:
            browser.close()
            browser = _new_browser(
                profile_dir=profile_dir / browser_engine,
                downloads_dir=downloads_dir,
                headless=False,
                browser_engine=browser_engine,
                remember_browser_login=remember_browser_login,
            )
            browser.navigate(requested_url)

        if _settled_auth_check(browser, requested_url).state is AuthState.AUTHENTICATED:
            if prefer_headless:
                browser = _resume_headless_session(
                    browser,
                    profile_dir=profile_dir,
                    downloads_dir=downloads_dir,
                    requested_url=requested_url,
                    browser_engine=browser_engine,
                    remember_browser_login=remember_browser_login,
                )
            return browser, False

        if auto_submit_saved_login and try_automatic_saved_login(
            browser, requested_url=requested_url
        ):
            if prefer_headless:
                browser = _resume_headless_session(
                    browser,
                    profile_dir=profile_dir,
                    downloads_dir=downloads_dir,
                    requested_url=requested_url,
                    browser_engine=browser_engine,
                    remember_browser_login=remember_browser_login,
                )
            return browser, False

        if on_manual_login is not None:
            on_manual_login()
        wait_for_manual_login(
            browser,
            requested_url=requested_url,
            timeout_seconds=timeout_seconds,
        )
        if prefer_headless:
            browser = _resume_headless_session(
                browser,
                profile_dir=profile_dir,
                downloads_dir=downloads_dir,
                requested_url=requested_url,
                browser_engine=browser_engine,
                remember_browser_login=remember_browser_login,
            )
        return browser, True
    except Exception:
        browser.close()
        raise


def login_interactively(
    *,
    profile_dir: Path,
    downloads_dir: Path,
    requested_url: str,
    browser_engine: str = "chromium",
    remember_browser_login: bool = False,
    auto_submit_saved_login: bool = False,
    timeout_seconds: int = 600,
    on_manual_login: Callable[[], None] | None = None,
) -> PersistentBrowser:
    """Always open a visible browser and persist the resulting local session."""

    browser = _new_browser(
        profile_dir=profile_dir / browser_engine,
        downloads_dir=downloads_dir,
        headless=False,
        browser_engine=browser_engine,
        remember_browser_login=remember_browser_login,
    )
    try:
        browser.navigate(requested_url)
        check = inspect_auth_state(browser.page, requested_url)
        if check.state is AuthState.AUTHENTICATED:
            browser.close_extra_pages()
        else:
            if auto_submit_saved_login and try_automatic_saved_login(
                browser, requested_url=requested_url
            ):
                return browser
            if on_manual_login is not None:
                on_manual_login()
            wait_for_manual_login(
                browser,
                requested_url=requested_url,
                timeout_seconds=timeout_seconds,
            )
        return browser
    except Exception:
        browser.close()
        raise
