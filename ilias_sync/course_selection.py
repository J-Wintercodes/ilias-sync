"""Pure helpers for applying the menu-bar course selection atomically."""

from __future__ import annotations

from dataclasses import replace

from ilias_sync.models import CourseConfig, DiscoveredCourse
from ilias_sync.utils import sanitize_filename


def apply_download_selection(
    courses: tuple[CourseConfig, ...],
    discovered_courses: tuple[DiscoveredCourse, ...],
    selected_urls: set[str],
) -> tuple[CourseConfig, ...]:
    """Apply one multi-course checkbox selection without dropping manual courses."""

    updated = list(courses)
    positions = {course.url: index for index, course in enumerate(updated)}
    used_names = {course.name.casefold() for course in updated}

    for discovered in discovered_courses:
        enabled = discovered.url in selected_urls
        position = positions.get(discovered.url)
        if position is not None:
            updated[position] = replace(updated[position], enabled=enabled)
            continue
        if not enabled:
            continue

        name = discovered.name
        if name.casefold() in used_names:
            name = f"{name} ({discovered.object_id})"
        suffix = 2
        unique_name = name
        while unique_name.casefold() in used_names:
            unique_name = f"{name} {suffix}"
            suffix += 1

        course = CourseConfig(
            name=unique_name,
            url=discovered.url,
            target_folder=sanitize_filename(discovered.name),
            enabled=True,
        )
        positions[course.url] = len(updated)
        used_names.add(course.name.casefold())
        updated.append(course)

    return tuple(updated)
