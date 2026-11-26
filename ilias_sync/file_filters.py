"""Validation and matching for user-selected file extensions."""

from __future__ import annotations

import re
from collections.abc import Iterable


_EXTENSION = re.compile(r"^\.[a-z0-9][a-z0-9_-]{0,15}(?:\.[a-z0-9][a-z0-9_-]{0,15})*$")


def normalize_excluded_extensions(values: Iterable[str]) -> tuple[str, ...]:
    """Accept `mp4` or `.mp4`, normalize case, and reject paths/patterns."""

    normalized: list[str] = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError("Dateiendungen müssen Text sein")
        extension = value.strip().casefold()
        if not extension:
            raise ValueError("Leere Dateiendungen sind nicht erlaubt")
        if not extension.startswith("."):
            extension = f".{extension}"
        if _EXTENSION.fullmatch(extension) is None:
            raise ValueError(f"Ungültige Dateiendung: {value}")
        if extension not in normalized:
            normalized.append(extension)
    return tuple(normalized)


def excluded_extension(filename: str, extensions: tuple[str, ...]) -> str | None:
    """Return the matching blocked suffix, preferring compound extensions."""

    name = filename.casefold().strip()
    for extension in sorted(extensions, key=len, reverse=True):
        if name.endswith(extension):
            return extension
    return None


def parse_extension_input(value: str) -> tuple[str, ...]:
    """Parse a simple comma-, semicolon-, or whitespace-separated UI value."""

    items = [item for item in re.split(r"[,;\s]+", value.strip()) if item]
    return normalize_excluded_extensions(items)
