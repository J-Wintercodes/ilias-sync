import pytest

from ilias_sync.file_filters import (
    excluded_extension,
    normalize_excluded_extensions,
    parse_extension_input,
)


def test_extension_input_is_normalized_and_case_insensitive() -> None:
    assert parse_extension_input("MP4, .mov; TAR.GZ  mp4") == (
        ".mp4",
        ".mov",
        ".tar.gz",
    )
    assert excluded_extension("Video.MP4", (".mp4",)) == ".mp4"
    assert excluded_extension("Archiv.tar.gz", (".gz", ".tar.gz")) == ".tar.gz"
    assert excluded_extension("Skript.pdf", (".mp4",)) is None


@pytest.mark.parametrize("value", ["*.mp4", "../mp4", ".", "mp 4"])
def test_invalid_extension_is_rejected(value: str) -> None:
    with pytest.raises(ValueError, match="Dateiendung"):
        normalize_excluded_extensions((value,))


def test_empty_ui_field_allows_all_types() -> None:
    assert parse_extension_input("  ") == ()
