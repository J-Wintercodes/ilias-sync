"""Shared, dependency-free data models."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class CourseConfig:
    name: str
    url: str
    target_folder: str
    enabled: bool = True
    include_folders: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class AppConfig:
    google_drive_path: Path
    headless: bool
    browser: str
    remember_browser_login: bool
    auto_submit_saved_login: bool
    sync_interval_minutes: int
    notifications: bool
    courses: tuple[CourseConfig, ...]
    source_path: Path
    excluded_extensions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AppPaths:
    root: Path
    browser_profile: Path
    database: Path
    logs: Path
    inspections: Path
    discovered_courses: Path
    temporary_downloads: Path


@dataclass(frozen=True, slots=True)
class InspectionLink:
    index: int
    text: str
    href: str
    aria_label: str | None = None
    title: str | None = None
    object_id_candidate: str | None = None
    html_excerpt: str = ""


@dataclass(frozen=True, slots=True)
class InspectionReport:
    schema_version: int
    generated_at: str
    course_name: str
    requested_url: str
    final_url: str
    page_title: str
    links: tuple[InspectionLink, ...] = field(default_factory=tuple)
    truncated: bool = False
    note: str = (
        "Sanitized diagnostic data only; cookies, storage and raw page HTML "
        "are deliberately excluded."
    )

    @classmethod
    def create(
        cls,
        *,
        course_name: str,
        requested_url: str,
        final_url: str,
        page_title: str,
        links: list[InspectionLink],
        truncated: bool,
    ) -> "InspectionReport":
        return cls(
            schema_version=1,
            generated_at=datetime.now(UTC).isoformat(),
            course_name=course_name,
            requested_url=requested_url,
            final_url=final_url,
            page_title=page_title,
            links=tuple(links),
            truncated=truncated,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class RemoteFile:
    """A file object discovered in an authenticated ILIAS course."""

    course_name: str
    remote_path: str
    filename: str
    download_url: str
    ilias_object_id: str | None = None
    remote_version: str | None = None
    file_size: int | None = None
    remote_modified: str | None = None


@dataclass(frozen=True, slots=True)
class RemoteFolder:
    name: str
    url: str
    ilias_object_id: str


@dataclass(frozen=True, slots=True)
class FailedCrawlTarget:
    """A single subfolder, exercise or assignment page that could not be read.

    It carries everything needed to crawl exactly this subtree again later,
    without revisiting the course root or any healthy sibling folder.
    """

    kind: str  # "folder" | "exercise" | "assignment"
    name: str
    url: str
    path_parts: tuple[str, ...]
    depth: int
    error: str
    ilias_object_id: str = ""
    exercise_id: str = ""
    assignment_id: str = ""
    # Folder ids from the course root down to (excluding) this target. ILIAS
    # pages link back to their parents (breadcrumbs); a retry must not climb
    # up and re-crawl healthy folders under a wrong local path.
    ancestor_ids: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return "/".join(self.path_parts) or self.name


@dataclass(frozen=True, slots=True)
class CrawlResult:
    files: tuple[RemoteFile, ...]
    top_level_folders: tuple[str, ...]
    pages_visited: int = 0
    failed_targets: tuple[FailedCrawlTarget, ...] = ()
    # Every folder/exercise id already handled, so later targeted retries skip
    # cross-links to healthy parts of the course.
    container_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DownloadedFile:
    filename: str
    local_path: Path
    file_size: int
    content_hash: str


@dataclass(frozen=True, slots=True)
class DiscoveredCourse:
    name: str
    url: str
    object_type: str
    object_id: str
