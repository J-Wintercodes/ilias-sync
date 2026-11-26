"""Local, privacy-preserving login status for desktop interfaces."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from pathlib import Path


class LoginStatus(Enum):
    NOT_SIGNED_IN = "not_signed_in"
    SAVED_UNVERIFIED = "saved_unverified"
    VERIFIED = "verified"
    REQUIRED = "required"


def infer_local_login_status(
    browser_profile_root: Path,
    browser_engine: str,
) -> LoginStatus:
    """Infer only whether local session data exists, without reading cookie values."""

    storage_state = (
        browser_profile_root
        / browser_engine
        / "playwright-storage-state.json"
    )
    if storage_state.is_file():
        return LoginStatus.SAVED_UNVERIFIED
    return LoginStatus.NOT_SIGNED_IN


def login_button_title(
    status: LoginStatus,
    *,
    checked_at: datetime | None = None,
) -> str:
    if status is LoginStatus.VERIFIED:
        suffix = f" ({checked_at.strftime('%H:%M')} geprüft)" if checked_at else ""
        return f"✓ Bei ILIAS angemeldet{suffix}"
    if status is LoginStatus.REQUIRED:
        return "⚠ ILIAS-Anmeldung erforderlich …"
    if status is LoginStatus.SAVED_UNVERIFIED:
        if checked_at is not None:
            return f"? ILIAS zuletzt {checked_at.strftime('%H:%M')} geprüft …"
        return "? ILIAS-Anmeldung prüfen …"
    return "Bei ILIAS anmelden …"
