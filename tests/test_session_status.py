from datetime import datetime
from pathlib import Path

from ilias_sync.session_status import (
    LoginStatus,
    infer_local_login_status,
    login_button_title,
)


def test_no_local_browser_state_requires_first_login(tmp_path: Path) -> None:
    assert infer_local_login_status(tmp_path, "firefox") is LoginStatus.NOT_SIGNED_IN
    assert login_button_title(LoginStatus.NOT_SIGNED_IN) == "Bei ILIAS anmelden …"


def test_existing_local_state_is_not_claimed_as_current_login(tmp_path: Path) -> None:
    state = tmp_path / "firefox" / "playwright-storage-state.json"
    state.parent.mkdir()
    state.write_text("{}", encoding="utf-8")

    assert infer_local_login_status(tmp_path, "firefox") is LoginStatus.SAVED_UNVERIFIED
    assert "prüfen" in login_button_title(LoginStatus.SAVED_UNVERIFIED)


def test_verified_login_shows_when_it_was_checked() -> None:
    title = login_button_title(
        LoginStatus.VERIFIED,
        checked_at=datetime(2026, 9, 20, 14, 35),
    )

    assert title == "✓ Bei ILIAS angemeldet (14:35 geprüft)"
    assert "erforderlich" in login_button_title(LoginStatus.REQUIRED)
