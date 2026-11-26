"""YAML configuration loading and validation."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from ilias_sync.file_filters import normalize_excluded_extensions
from ilias_sync.models import AppConfig, CourseConfig
from ilias_sync.utils import atomic_write_text, validate_relative_folder


SYNC_INTERVAL_MINUTES = {0, 60, 180, 360, 720, 1440}
LEGACY_SYNC_INTERVAL_MINUTES = {15, 30}


class ConfigurationError(ValueError):
    pass


def _reject_unknown_keys(
    mapping: dict[str, Any], allowed: set[str], context: str
) -> None:
    unknown = sorted(str(key) for key in mapping if key not in allowed)
    if unknown:
        raise ConfigurationError(
            f"{context} enthaelt unbekannte Felder: {', '.join(unknown)}"
        )


def _required_string(mapping: dict[str, Any], key: str, context: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"{context}.{key} muss eine nicht-leere Zeichenkette sein")
    return value.strip()


def _validate_url(value: str, context: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ConfigurationError(
            f"{context}.url muss eine vollstaendige http(s)-Kurs-URL sein; "
            "bitte den Platzhalter in config.yaml ersetzen"
        )
    if parsed.username is not None or parsed.password is not None:
        raise ConfigurationError(
            f"{context}.url darf keine eingebetteten Zugangsdaten enthalten"
        )
    return value


def validate_course(
    *,
    name: str,
    url: str,
    target_folder: str,
    enabled: bool = True,
    include_folders: tuple[str, ...] | None = None,
    context: str = "course",
) -> CourseConfig:
    cleaned_name = name.strip()
    if not cleaned_name:
        raise ConfigurationError(f"{context}.name muss eine nicht-leere Zeichenkette sein")
    cleaned_url = _validate_url(url.strip(), context)
    try:
        cleaned_target = validate_relative_folder(target_folder.strip())
    except ValueError as exc:
        raise ConfigurationError(f"{context}.target_folder: {exc}") from exc
    if not isinstance(enabled, bool):
        raise ConfigurationError(f"{context}.enabled muss true oder false sein")
    if include_folders is not None:
        if any(not isinstance(folder, str) or not folder.strip() for folder in include_folders):
            raise ConfigurationError(
                f"{context}.include_folders darf nur nicht-leere Ordnernamen enthalten"
            )
        cleaned_folders = tuple(dict.fromkeys(folder.strip() for folder in include_folders))
    else:
        cleaned_folders = None
    return CourseConfig(
        name=cleaned_name,
        url=cleaned_url,
        target_folder=cleaned_target,
        enabled=enabled,
        include_folders=cleaned_folders,
    )


def load_config(path: Path | str = Path("config.yaml")) -> AppConfig:
    source_path = Path(path).expanduser().resolve(strict=False)
    if not source_path.is_file():
        raise ConfigurationError(
            f"Konfigurationsdatei nicht gefunden: {source_path}. "
            "Zuerst 'cp config.example.yaml config.yaml' ausfuehren."
        )

    try:
        raw = yaml.safe_load(source_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"Ungueltiges YAML in {source_path}: {exc}") from exc
    except OSError as exc:
        raise ConfigurationError(f"Konfiguration kann nicht gelesen werden: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigurationError("Die oberste YAML-Ebene muss ein Mapping sein")
    _reject_unknown_keys(
        raw,
        {
            "google_drive_path",
            "headless",
            "browser",
            "remember_browser_login",
            "auto_submit_saved_login",
            "sync_interval_minutes",
            "notifications",
            "excluded_extensions",
            "courses",
        },
        "config",
    )

    drive_value = _required_string(raw, "google_drive_path", "config")
    expanded_drive = Path(os.path.expandvars(drive_value)).expanduser()
    if not expanded_drive.is_absolute():
        raise ConfigurationError("google_drive_path muss ein absoluter Pfad sein")
    drive_path = expanded_drive.resolve(strict=False)

    headless = raw.get("headless", True)
    if not isinstance(headless, bool):
        raise ConfigurationError("config.headless muss true oder false sein")

    browser = raw.get("browser", "chromium")
    if browser not in {"chromium", "firefox"}:
        raise ConfigurationError("config.browser muss 'chromium' oder 'firefox' sein")

    remember_browser_login = raw.get("remember_browser_login", False)
    if not isinstance(remember_browser_login, bool):
        raise ConfigurationError("config.remember_browser_login muss true oder false sein")

    auto_submit_saved_login = raw.get("auto_submit_saved_login", False)
    if not isinstance(auto_submit_saved_login, bool):
        raise ConfigurationError("config.auto_submit_saved_login muss true oder false sein")
    if auto_submit_saved_login and not remember_browser_login:
        raise ConfigurationError(
            "config.auto_submit_saved_login erfordert remember_browser_login: true"
        )

    sync_interval_minutes = raw.get("sync_interval_minutes", 0)
    if not isinstance(sync_interval_minutes, int) or isinstance(
        sync_interval_minutes, bool
    ):
        raise ConfigurationError(
            "config.sync_interval_minutes muss 0, 60, 180, 360, 720 oder 1440 sein"
        )
    if sync_interval_minutes in LEGACY_SYNC_INTERVAL_MINUTES:
        sync_interval_minutes = 60
    elif sync_interval_minutes not in SYNC_INTERVAL_MINUTES:
        raise ConfigurationError(
            "config.sync_interval_minutes muss 0, 60, 180, 360, 720 oder 1440 sein"
        )

    notifications = raw.get("notifications", True)
    if not isinstance(notifications, bool):
        raise ConfigurationError("config.notifications muss true oder false sein")

    raw_excluded = raw.get("excluded_extensions", [])
    if not isinstance(raw_excluded, list):
        raise ConfigurationError("config.excluded_extensions muss eine Liste sein")
    try:
        excluded_extensions = normalize_excluded_extensions(raw_excluded)
    except ValueError as exc:
        raise ConfigurationError(f"config.excluded_extensions: {exc}") from exc

    raw_courses = raw.get("courses")
    if not isinstance(raw_courses, list) or not raw_courses:
        raise ConfigurationError("config.courses muss mindestens einen Kurs enthalten")

    courses: list[CourseConfig] = []
    seen_names: set[str] = set()
    for index, raw_course in enumerate(raw_courses, start=1):
        context = f"config.courses[{index}]"
        if not isinstance(raw_course, dict):
            raise ConfigurationError(f"{context} muss ein Mapping sein")
        _reject_unknown_keys(
            raw_course,
            {"name", "url", "target_folder", "enabled", "include_folders"},
            context,
        )
        name = _required_string(raw_course, "name", context)
        normalized_name = name.casefold()
        if normalized_name in seen_names:
            raise ConfigurationError(f"Kursname ist nicht eindeutig: {name}")
        seen_names.add(normalized_name)
        target_folder_raw = _required_string(raw_course, "target_folder", context)
        include_folders_raw = raw_course.get("include_folders")
        if include_folders_raw is not None and not isinstance(include_folders_raw, list):
            raise ConfigurationError(f"{context}.include_folders muss eine Liste sein")
        courses.append(
            validate_course(
                name=name,
                url=_required_string(raw_course, "url", context),
                target_folder=target_folder_raw,
                enabled=raw_course.get("enabled", True),
                include_folders=(
                    tuple(include_folders_raw)
                    if isinstance(include_folders_raw, list)
                    else None
                ),
                context=context,
            )
        )

    return AppConfig(
        google_drive_path=drive_path,
        headless=headless,
        browser=browser,
        remember_browser_login=remember_browser_login,
        auto_submit_saved_login=auto_submit_saved_login,
        sync_interval_minutes=sync_interval_minutes,
        notifications=notifications,
        courses=tuple(courses),
        source_path=source_path,
        excluded_extensions=excluded_extensions,
    )


def save_config(config: AppConfig) -> None:
    """Persist menu-bar changes through the same validated YAML schema."""

    course_names = [course.name.casefold() for course in config.courses]
    if not config.courses:
        raise ConfigurationError("Mindestens ein Kurs muss konfiguriert bleiben")
    if len(course_names) != len(set(course_names)):
        raise ConfigurationError("Kursnamen muessen eindeutig sein")
    if config.sync_interval_minutes not in SYNC_INTERVAL_MINUTES:
        raise ConfigurationError(
            "Sync-Intervall muss 0, 60, 180, 360, 720 oder 1440 Minuten sein"
        )
    if config.auto_submit_saved_login and not config.remember_browser_login:
        raise ConfigurationError(
            "Automatisches Absenden erfordert den lokalen Browser-Passwortspeicher"
        )
    try:
        excluded_extensions = normalize_excluded_extensions(config.excluded_extensions)
    except ValueError as exc:
        raise ConfigurationError(f"Ausgeschlossene Dateiendungen: {exc}") from exc

    payload = {
        "google_drive_path": str(config.google_drive_path),
        "headless": config.headless,
        "browser": config.browser,
        "remember_browser_login": config.remember_browser_login,
        "auto_submit_saved_login": config.auto_submit_saved_login,
        "sync_interval_minutes": config.sync_interval_minutes,
        "notifications": config.notifications,
        "excluded_extensions": list(excluded_extensions),
        "courses": [
            {
                "name": course.name,
                "url": course.url,
                "target_folder": course.target_folder,
                "enabled": course.enabled,
                **(
                    {"include_folders": list(course.include_folders)}
                    if course.include_folders is not None
                    else {}
                ),
            }
            for course in config.courses
        ],
    }
    yaml_text = yaml.safe_dump(
        payload,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    atomic_write_text(config.source_path, yaml_text, mode=0o600)
    # Verify the just-written file using the normal loader. This also keeps the
    # menu editor and CLI validation from drifting apart.
    load_config(config.source_path)


def select_course(config: AppConfig, name: str) -> CourseConfig:
    matches = [course for course in config.courses if course.name.casefold() == name.casefold()]
    if not matches:
        available = ", ".join(course.name for course in config.courses)
        raise ConfigurationError(f"Unbekannter Kurs '{name}'. Konfiguriert: {available}")
    return matches[0]
