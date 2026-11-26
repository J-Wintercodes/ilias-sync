"""Small filesystem and redaction helpers."""

from __future__ import annotations

import html
import json
import os
import re
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ilias_sync.models import AppPaths


_SENSITIVE_QUERY_KEY = re.compile(
    r"(?:pass(?:word)?|token|secret|session|sess(?:ion)?id|csrf|xsrf|"
    r"authorization|auth[_-]?code|samlresponse|relaystate|ticket)",
    re.IGNORECASE,
)
_OBJECT_ID_KEYS = {
    "ref_id",
    "obj_id",
    "object_id",
    "file_id",
    "folder_id",
}
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE = re.compile(r"\s+")
_WINDOWS_INVALID_CHARS = re.compile(r'[<>:"/\\|?*]')
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


def get_app_paths(
    home: Path | None = None,
    *,
    platform_name: str | None = None,
    environ: dict[str, str] | None = None,
) -> AppPaths:
    platform_value = platform_name or sys.platform
    environment = environ if environ is not None else os.environ
    if home is None and platform_value == "win32" and environment.get("LOCALAPPDATA"):
        root = Path(environment["LOCALAPPDATA"]) / "ILIAS Sync"
    else:
        root = (home or Path.home()) / ".ilias-sync"
    return AppPaths(
        root=root,
        browser_profile=root / "browser-profile",
        database=root / "sync.db",
        logs=root / "logs",
        inspections=root / "inspections",
        discovered_courses=root / "discovered-courses.json",
        temporary_downloads=root / "tmp",
    )


def ensure_private_directory(path: Path) -> Path:
    """Create a local-only directory and tighten its mode where supported."""

    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        path.chmod(0o700)
    except OSError:
        # Some mounted filesystems do not expose POSIX modes.
        pass
    return path


def sanitize_filename(value: str, *, fallback: str = "unbenannt") -> str:
    """Return a macOS-safe single path component."""

    cleaned = unicodedata.normalize("NFC", value)
    cleaned = _CONTROL_CHARS.sub("", cleaned)
    cleaned = _WINDOWS_INVALID_CHARS.sub("-", cleaned)
    cleaned = _WHITESPACE.sub(" ", cleaned).strip(" .")
    if cleaned in {"", ".", ".."}:
        cleaned = fallback
    if Path(cleaned).stem.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"

    # APFS/HFS+ allow 255 UTF-8 bytes per component. Preserve the extension
    # when shortening a very long name.
    if len(cleaned.encode("utf-8")) > 255:
        suffix = Path(cleaned).suffix
        suffix_bytes = len(suffix.encode("utf-8"))
        budget = max(1, 255 - suffix_bytes)
        stem = Path(cleaned).stem
        while len(stem.encode("utf-8")) > budget:
            stem = stem[:-1]
        cleaned = f"{stem}{suffix}"
    return cleaned


def validate_relative_folder(value: str) -> str:
    """Validate a configured folder while allowing intentional nesting."""

    if value.strip() in {"", ".", ".."}:
        raise ValueError("target_folder muss ein sicherer relativer Pfad sein")
    candidate = Path(value)
    # On Windows "/absolut" is not is_absolute() (no drive), but it is still
    # rooted and must never be accepted as a relative target folder.
    if (
        value.strip().startswith(("/", "\\"))
        or candidate.is_absolute()
        or candidate.drive
        or any(part in {"", ".", ".."} for part in candidate.parts)
    ):
        raise ValueError("target_folder muss ein sicherer relativer Pfad sein")
    return str(Path(*(sanitize_filename(part) for part in candidate.parts)))


def safe_join(base: Path, relative: str) -> Path:
    """Join a relative path without permitting escape from *base*."""

    target = (base / relative).resolve(strict=False)
    resolved_base = base.resolve(strict=False)
    if not target.is_relative_to(resolved_base):
        raise ValueError("Zielpfad liegt ausserhalb des konfigurierten Basisordners")
    return target


STATUS_PREFIXES: tuple[str, ...] = ("☑️ ", "☑ ", "✅ ", "⬜ ")


def find_matching_prefixed_child(parent_dir: Path, expected_name: str) -> Path:
    """Return a matching child in `parent_dir`.
    
    If a child with a known status prefix (e.g. '☑️ ' or '⬜ ') matches
    `expected_name`, prefer that child. Otherwise return `parent_dir / expected_name`.
    """
    # Fast path: an exact prefixed sibling costs one stat instead of a
    # directory listing (which is slow on OneDrive/Google Drive folders).
    for prefix in STATUS_PREFIXES:
        candidate = parent_dir / f"{prefix}{expected_name}"
        try:
            if candidate.exists():
                return candidate
        except OSError:
            break
    plain = parent_dir / expected_name
    try:
        if plain.exists():
            return plain
    except OSError:
        pass
    try:
        if parent_dir.is_dir():
            for child in parent_dir.iterdir():
                cname = child.name
                for prefix in STATUS_PREFIXES:
                    if cname.startswith(prefix) and cname[len(prefix):].strip() == expected_name:
                        return child
    except OSError:
        pass
    return parent_dir / expected_name


def resolve_prefixed_path(path: Path) -> Path:
    """Resolve any path segment that may exist on disk with a status prefix."""
    try:
        if path.exists():
            return path
    except OSError:
        pass
    parts = path.parts
    if not parts:
        return path
    current = Path(parts[0])
    for part in parts[1:]:
        current = find_matching_prefixed_child(current, part)
    return current


def compact_text(value: str | None, *, limit: int = 300) -> str:
    text = _WHITESPACE.sub(" ", value or "").strip()
    if len(text) <= limit:
        return text
    return f"{text[: max(0, limit - 1)]}…"


def sanitize_url(value: str) -> str:
    """Redact credentials and sensitive query values while retaining object IDs."""

    try:
        parts = urlsplit(value)
    except ValueError:
        return "[ungueltige URL]"

    try:
        hostname = parts.hostname or ""
        port_number = parts.port
    except ValueError:
        return "[ungueltige URL]"
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    port = f":{port_number}" if port_number else ""
    netloc = f"{hostname}{port}" if parts.netloc else ""

    safe_query: list[tuple[str, str]] = []
    for key, item_value in parse_qsl(parts.query, keep_blank_values=True):
        sensitive_value = _SENSITIVE_QUERY_KEY.search(item_value)
        safe_query.append(
            (
                key,
                "[REDACTED]"
                if _SENSITIVE_QUERY_KEY.search(key) or sensitive_value
                else item_value,
            )
        )

    # Fragments are not useful for identifying ILIAS objects and may contain
    # identity-provider state in modern SSO flows.
    return urlunsplit((parts.scheme, netloc, parts.path, urlencode(safe_query), ""))


def object_id_candidate(url: str) -> str | None:
    try:
        query = parse_qsl(urlsplit(url).query, keep_blank_values=False)
    except ValueError:
        return None
    for key, value in query:
        if key.lower() in _OBJECT_ID_KEYS and value:
            return f"{key.lower()}:{compact_text(value, limit=120)}"
    return None


def make_safe_anchor_excerpt(
    *, href: str, text: str, aria_label: str | None, title: str | None
) -> str:
    attributes = [f'href="{html.escape(href, quote=True)}"']
    if aria_label:
        attributes.append(f'aria-label="{html.escape(aria_label, quote=True)}"')
    if title:
        attributes.append(f'title="{html.escape(title, quote=True)}"')
    return f"<a {' '.join(attributes)}>{html.escape(text)}</a>"


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_text(
        path,
        f"{json.dumps(payload, ensure_ascii=False, indent=2)}\n",
    )


def atomic_write_text(path: Path, content: str, *, mode: int = 0o600) -> None:
    """Replace a text file atomically without leaving a partial write behind."""

    path.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_name, mode)
        os.replace(temporary_name, path)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", normalized).strip("-").lower()
    return slug or "kurs"
