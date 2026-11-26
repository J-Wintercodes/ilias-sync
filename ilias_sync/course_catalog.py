"""Discovery and local caching of ILIAS course/group memberships."""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ilias_sync.models import DiscoveredCourse
from ilias_sync.selectors import SELECTORS
from ilias_sync.utils import atomic_write_json, compact_text, sanitize_url


_GOTO_PATH = re.compile(r"^/goto\.php/(?P<type>crs|grp)/(?P<id>\d+)/?$")
_GOTO_TARGET = re.compile(r"^(?P<type>crs|grp)_(?P<id>\d+)$")


def parse_membership_link(
    *, text: str, href: str, expected_hostname: str
) -> DiscoveredCourse | None:
    """Recognize the stable object route observed on Mannheim ILIAS 10."""

    cleaned_text = compact_text(text, limit=300)
    if not cleaned_text:
        return None
    try:
        parsed = urlsplit(href)
    except ValueError:
        return None
    if not parsed.hostname or parsed.hostname.casefold() != expected_hostname.casefold():
        return None

    match = _GOTO_PATH.fullmatch(parsed.path)
    if match is None and parsed.path.rstrip("/") == "/goto.php":
        target = parse_qs(parsed.query).get("target", [""])[0]
        match = _GOTO_TARGET.fullmatch(target)
    if match is None:
        return None

    object_type = "course" if match.group("type") == "crs" else "group"
    return DiscoveredCourse(
        name=cleaned_text,
        url=sanitize_url(href),
        object_type=object_type,
        object_id=match.group("id"),
    )


def discover_memberships(page: Any, *, expected_hostname: str) -> list[DiscoveredCourse]:
    raw_links: list[dict[str, str]] = page.locator(SELECTORS.visible_links).evaluate_all(
        """
        (elements) => elements
          .filter((element) => {
            const style = window.getComputedStyle(element);
            const rect = element.getBoundingClientRect();
            return style.visibility !== 'hidden' && style.display !== 'none' &&
              rect.width > 0 && rect.height > 0;
          })
          .map((element) => ({
            text: element.innerText || element.textContent || '',
            href: element.href || element.getAttribute('href') || ''
          }))
        """
    )
    discovered: list[DiscoveredCourse] = []
    seen: set[tuple[str, str]] = set()
    for raw in raw_links:
        item = parse_membership_link(
            text=str(raw.get("text", "")),
            href=str(raw.get("href", "")),
            expected_hostname=expected_hostname,
        )
        if item is None:
            continue
        identity = (item.object_type, item.object_id)
        if identity not in seen:
            seen.add(identity)
            discovered.append(item)
    return discovered


def write_course_catalog(path: Path, courses: list[DiscoveredCourse]) -> None:
    atomic_write_json(
        path,
        {
            "schema_version": 1,
            "generated_at": datetime.now(UTC).isoformat(),
            "courses": [asdict(course) for course in courses],
        },
    )


def read_course_catalog(path: Path) -> tuple[DiscoveredCourse, ...]:
    if not path.is_file():
        return ()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        raw_courses = payload.get("courses", [])
        courses = tuple(
            DiscoveredCourse(
                name=str(item["name"]),
                url=str(item["url"]),
                object_type=str(item["object_type"]),
                object_id=str(item["object_id"]),
            )
            for item in raw_courses
        )
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return ()
    return courses
