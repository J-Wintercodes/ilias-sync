from pathlib import Path

import pytest

from ilias_sync.utils import (
    get_app_paths,
    object_id_candidate,
    safe_join,
    sanitize_filename,
    sanitize_url,
)


def test_sanitize_filename_removes_macos_separators() -> None:
    assert sanitize_filename(" VL/01: Einführung.pdf ") == "VL-01- Einführung.pdf"


def test_sanitize_filename_is_windows_safe() -> None:
    assert sanitize_filename('Aufgabe<1>?*.txt') == "Aufgabe-1---.txt"
    assert sanitize_filename("CON.txt") == "_CON.txt"


def test_windows_app_paths_use_local_app_data(tmp_path: Path) -> None:
    paths = get_app_paths(
        platform_name="win32",
        environ={"LOCALAPPDATA": str(tmp_path)},
    )

    assert paths.root == tmp_path / "ILIAS Sync"
    assert paths.browser_profile == paths.root / "browser-profile"


def test_sanitize_url_redacts_session_but_keeps_object_id() -> None:
    url = "https://ilias.example.edu/goto.php?ref_id=42&session_id=top-secret#state"
    sanitized = sanitize_url(url)

    assert "top-secret" not in sanitized
    assert "ref_id=42" in sanitized
    assert "%5BREDACTED%5D" in sanitized
    assert "#" not in sanitized
    assert object_id_candidate(sanitized) == "ref_id:42"


def test_sanitize_url_redacts_nested_sensitive_value() -> None:
    url = "https://example.edu/start?return_to=https%3A%2F%2Fidp.example%2F%3Ftoken%3Dsecret"
    sanitized = sanitize_url(url)

    assert "secret" not in sanitized
    assert "%5BREDACTED%5D" in sanitized


def test_safe_join_prevents_escape(tmp_path: Path) -> None:
    assert safe_join(tmp_path, "Kurs/Unterordner") == tmp_path / "Kurs/Unterordner"
    with pytest.raises(ValueError):
        safe_join(tmp_path, "../ausserhalb")
