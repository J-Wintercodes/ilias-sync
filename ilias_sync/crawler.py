"""Semantic crawler based on inspected Mannheim ILIAS object routes."""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ilias_sync.browser import BrowserError, NetworkUnavailableError, PlaywrightError
from ilias_sync.models import (
    CrawlResult,
    CourseConfig,
    FailedCrawlTarget,
    InspectionLink,
    InspectionReport,
    RemoteFile,
    RemoteFolder,
)
from ilias_sync.selectors import SELECTORS
from ilias_sync.utils import (
    compact_text,
    make_safe_anchor_excerpt,
    object_id_candidate,
    sanitize_url,
)


logger = logging.getLogger(__name__)

_FOLDER_PATH = re.compile(r"^/goto\.php/fold/(?P<id>\d+)/?$")
_EXERCISE_PATH = re.compile(r"^/goto\.php/exc/(?P<id>\d+)/?$")
# Link texts on the exercise overview that point to an assignment but are not
# its title (e.g. the "show instructions" shortcut).
_GENERIC_ASSIGNMENT_TEXTS = {
    "arbeitsanweisung anzeigen",
    "show instructions",
    "übersicht",
    "übersicht (ausgewählte)",
}


def should_visit_top_level_folder(course: CourseConfig, folder_name: str) -> bool:
    return course.include_folders is None or folder_name in course.include_folders


def _lower_query(href: str, expected_hostname: str) -> dict[str, str] | None:
    try:
        parsed = urlsplit(href)
        raw_query = parse_qs(parsed.query, keep_blank_values=True)
    except ValueError:
        return None
    if not parsed.hostname or parsed.hostname.casefold() != expected_hostname.casefold():
        return None
    return {key.casefold(): values[0] for key, values in raw_query.items() if values}


def parse_exercise_link(
    *, text: str, href: str, expected_hostname: str
) -> RemoteFolder | None:
    """Recognise an ILIAS exercise object (e.g. "Projektblätter")."""

    name = compact_text(text, limit=300)
    if not name:
        return None
    try:
        parsed = urlsplit(href)
    except ValueError:
        return None
    if not parsed.hostname or parsed.hostname.casefold() != expected_hostname.casefold():
        return None
    match = _EXERCISE_PATH.fullmatch(parsed.path)
    if match is None:
        return None
    return RemoteFolder(
        name=name,
        url=sanitize_url(href),
        ilias_object_id=match.group("id"),
    )


def parse_exercise_mode_all_link(
    *, href: str, expected_hostname: str, exercise_id: str
) -> str | None:
    """Return the overview URL of the "Alle" entry from the mode dropdown."""

    query = _lower_query(href, expected_hostname)
    if query is None:
        return None
    if (
        query.get("cmd", "").casefold() == "showoverview"
        and query.get("cmdclass", "").casefold() == "ilobjexercisegui"
        and query.get("ref_id") == exercise_id
        and query.get("mode", "").casefold() == "all"
    ):
        return href
    return None


def parse_assignment_link(
    *, text: str, href: str, expected_hostname: str, exercise_id: str
) -> tuple[str, str, str] | None:
    """Return (assignment id, name, url) for an assignment presentation link."""

    query = _lower_query(href, expected_hostname)
    if query is None:
        return None
    assignment_id = query.get("ass_id", "")
    if (
        query.get("cmdclass", "").casefold() != "ilassignmentpresentationgui"
        or query.get("ref_id") != exercise_id
        or not assignment_id.isdigit()
    ):
        return None
    name = compact_text(text, limit=300)
    if name.casefold() in _GENERIC_ASSIGNMENT_TEXTS:
        name = ""
    return assignment_id, name, href


def parse_assignment_file_link(
    *,
    href: str,
    expected_hostname: str,
    exercise_id: str,
    assignment_id: str,
    course_name: str,
    remote_path: str,
) -> RemoteFile | None:
    """Recognise a download link for an assignment's instruction file."""

    query = _lower_query(href, expected_hostname)
    if query is None:
        return None
    filename = query.get("file", "")
    if (
        query.get("cmd", "").casefold() != "downloadfile"
        or query.get("cmdclass", "").casefold() != "ilexsubmissiongui"
        or query.get("ref_id") != exercise_id
        or query.get("ass_id") != assignment_id
        or not filename
    ):
        return None
    return RemoteFile(
        course_name=course_name,
        remote_path=remote_path,
        filename=compact_text(filename, limit=300),
        download_url=sanitize_url(href),
        # Exercise files have no ILIAS object id of their own; this synthetic
        # key keeps them unique and stable in the sync database.
        ilias_object_id=f"exc:{exercise_id}:{assignment_id}:{filename}",
    )


def parse_folder_link(
    *, text: str, href: str, expected_hostname: str
) -> RemoteFolder | None:
    name = compact_text(text, limit=300)
    if not name:
        return None
    try:
        parsed = urlsplit(href)
    except ValueError:
        return None
    if not parsed.hostname or parsed.hostname.casefold() != expected_hostname.casefold():
        return None
    match = _FOLDER_PATH.fullmatch(parsed.path)
    if match is None:
        return None
    return RemoteFolder(
        name=name,
        url=sanitize_url(href),
        ilias_object_id=match.group("id"),
    )


def parse_file_link(
    *,
    text: str,
    href: str,
    expected_hostname: str,
    course_name: str,
    remote_path: str,
) -> RemoteFile | None:
    name = compact_text(text, limit=300)
    if not name:
        return None
    try:
        parsed = urlsplit(href)
        raw_query = parse_qs(parsed.query, keep_blank_values=True)
    except ValueError:
        return None
    if not parsed.hostname or parsed.hostname.casefold() != expected_hostname.casefold():
        return None
    query = {key.casefold(): values for key, values in raw_query.items()}
    command = (query.get("cmd") or [""])[0].casefold()
    command_class = (query.get("cmdclass") or [""])[0].casefold()
    object_id = (query.get("ref_id") or [""])[0]
    if command != "sendfile" or command_class != "ilobjfilegui" or not object_id.isdigit():
        return None
    version = (query.get("v") or [None])[0]
    return RemoteFile(
        course_name=course_name,
        remote_path=remote_path,
        filename=name,
        download_url=sanitize_url(href),
        ilias_object_id=object_id,
        remote_version=str(version) if version is not None else None,
    )


def _visible_links(page: Any) -> list[dict[str, str]]:
    return page.locator(SELECTORS.visible_links).evaluate_all(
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


def _exercise_links(page: Any) -> list[dict[str, str]]:
    """Collect anchors and UI buttons, including entries of closed dropdowns.

    The exercise mode selector ("Laufende/Kommende/Vergangene/Alle") renders
    its entries as buttons with a ``data-action`` URL that are hidden until the
    dropdown is opened, so visibility is deliberately not required here.
    """

    return page.locator("a[href], button[data-action]").evaluate_all(
        """
        (elements) => elements.map((element) => {
          let href = element.href || element.getAttribute('href') ||
            element.getAttribute('data-action') || '';
          try { href = new URL(href, document.baseURI).href; } catch (e) {}
          return {
            text: element.innerText || element.textContent || '',
            href: href
          };
        })
        """
    )


class _DepthExceeded(RuntimeError):
    pass


def _is_transient(exc: BaseException) -> bool:
    """Navigation/browser problems that are worth loading again later."""

    return isinstance(exc, (BrowserError, PlaywrightError, TimeoutError, ConnectionError))


def _describe(exc: BaseException) -> str:
    text = str(exc).strip()
    return text[:300] if text else type(exc).__name__


class _Crawler:
    """Serial ILIAS crawler that isolates failures per subtree.

    A broken subfolder, exercise or assignment page never discards what was
    already found. It is recorded as a ``FailedCrawlTarget`` so the caller can
    later reload exactly this page instead of the whole course.
    """

    def __init__(
        self,
        browser: Any,
        course: CourseConfig,
        *,
        max_depth: int,
        known_file_ids: set[str] | None = None,
        known_container_ids: set[str] | None = None,
    ) -> None:
        self.browser = browser
        self.course = course
        self.max_depth = max_depth
        self.hostname = urlsplit(course.url).hostname or ""
        self.files: list[RemoteFile] = []
        self.seen_files: set[str] = set(known_file_ids or ())
        self.seen_folders: set[str] = set(known_container_ids or ())
        self.seen_exercises: set[str] = set(known_container_ids or ())
        self.top_level_folders: list[str] = []
        self.pages_visited = 0
        self.failed: list[FailedCrawlTarget] = []
        # Once the network is definitely gone, remaining pages are queued for
        # a later retry round instead of each one waiting minutes on its own.
        self.network_down: BaseException | None = None

    # ------------------------------------------------------------ helpers
    def _open(self, url: str) -> None:
        if self.network_down is not None:
            raise self.network_down
        try:
            self.browser.navigate(url)
        except NetworkUnavailableError as exc:
            self.network_down = exc
            raise

    def _add_file(self, remote_file: RemoteFile) -> None:
        key = remote_file.ilias_object_id or remote_file.download_url
        if key in self.seen_files:
            return
        self.seen_files.add(key)
        self.files.append(remote_file)

    def _record(self, target: FailedCrawlTarget) -> None:
        self.failed.append(target)
        logger.warning(
            "%s '%s' konnte nicht geladen werden (%s); wird gezielt nachgeladen",
            {"folder": "Ordner", "exercise": "Übung", "assignment": "Aufgabe"}.get(
                target.kind, target.kind
            ),
            target.label,
            target.error,
        )

    # ------------------------------------------------------------ folders
    def visit(
        self,
        url: str,
        path_parts: tuple[str, ...],
        depth: int,
        *,
        already_loaded: bool = False,
        chain: tuple[str, ...] = (),
    ) -> None:
        """Visit one folder page; *chain* holds its own and all ancestor ids."""

        if depth > self.max_depth:
            raise _DepthExceeded(f"Maximale Ordnertiefe ({self.max_depth}) überschritten")
        if not already_loaded:
            self._open(url)
        self.pages_visited += 1
        raw_links = _visible_links(self.browser.page)
        self.browser.close_extra_pages()

        child_folders: list[RemoteFolder] = []
        child_exercises: list[RemoteFolder] = []
        queued_folder_ids: set[str] = set()
        remote_path = "/".join(path_parts)
        for raw in raw_links:
            href = str(raw.get("href", ""))
            text = str(raw.get("text", ""))
            remote_file = parse_file_link(
                text=text,
                href=href,
                expected_hostname=self.hostname,
                course_name=self.course.name,
                remote_path=remote_path,
            )
            if remote_file is not None:
                self._add_file(remote_file)
                continue
            exercise = parse_exercise_link(text=text, href=href, expected_hostname=self.hostname)
            if exercise is not None:
                if exercise.ilias_object_id not in self.seen_exercises:
                    self.seen_exercises.add(exercise.ilias_object_id)
                    child_exercises.append(exercise)
                continue
            folder = parse_folder_link(text=text, href=href, expected_hostname=self.hostname)
            if (
                folder is not None
                and folder.ilias_object_id not in self.seen_folders
                and folder.ilias_object_id not in queued_folder_ids
            ):
                queued_folder_ids.add(folder.ilias_object_id)
                child_folders.append(folder)

        for folder in child_folders:
            if depth == 0:
                self.top_level_folders.append(folder.name)
                if not should_visit_top_level_folder(self.course, folder.name):
                    continue
            self.seen_folders.add(folder.ilias_object_id)
            self.visit_folder_safely(
                FailedCrawlTarget(
                    kind="folder",
                    name=folder.name,
                    url=folder.url,
                    path_parts=(*path_parts, folder.name),
                    depth=depth + 1,
                    error="",
                    ilias_object_id=folder.ilias_object_id,
                    ancestor_ids=chain,
                )
            )

        for exercise in child_exercises:
            if depth == 0:
                self.top_level_folders.append(exercise.name)
                if not should_visit_top_level_folder(self.course, exercise.name):
                    continue
            self.visit_exercise_safely(
                exercise, (*path_parts, exercise.name), depth + 1, ancestors=chain
            )

    def visit_folder_safely(self, target: FailedCrawlTarget) -> None:
        try:
            self.visit(
                target.url,
                target.path_parts,
                target.depth,
                chain=(*target.ancestor_ids, target.ilias_object_id),
            )
        except _DepthExceeded as exc:
            logger.warning("Ordner '%s' übersprungen: %s", target.label, exc)
        except Exception as exc:
            self._record(_with_error(target, exc))

    # ------------------------------------------------------------ exercises
    def visit_exercise_safely(
        self,
        exercise: RemoteFolder,
        path_parts: tuple[str, ...],
        depth: int,
        *,
        ancestors: tuple[str, ...] = (),
    ) -> None:
        files_before = len(self.files)
        try:
            self.visit_exercise(exercise, path_parts, depth)
        except Exception as exc:
            if _is_transient(exc):
                self._record(
                    FailedCrawlTarget(
                        kind="exercise",
                        name=exercise.name,
                        url=exercise.url,
                        path_parts=path_parts,
                        depth=depth,
                        error=_describe(exc),
                        ilias_object_id=exercise.ilias_object_id,
                        exercise_id=exercise.ilias_object_id,
                        ancestor_ids=ancestors,
                    )
                )
            else:
                # Exercises are an optional extra: a changed ILIAS layout must
                # never break the regular folder sync.
                logger.warning(
                    "Übung '%s' konnte nicht vollständig gelesen werden (%s)",
                    exercise.name,
                    type(exc).__name__,
                )
        logger.info(
            "Übung '%s': %d Dateien gefunden", exercise.name, len(self.files) - files_before
        )

    def visit_exercise(
        self, exercise: RemoteFolder, path_parts: tuple[str, ...], depth: int
    ) -> None:
        """Collect instruction files of all assignments (past, current, future)."""

        exercise_id = exercise.ilias_object_id
        self._open(exercise.url)
        self.pages_visited += 1
        raw_links = _exercise_links(self.browser.page)
        self.browser.close_extra_pages()

        mode_all_url = next(
            (
                url
                for raw in raw_links
                if (
                    url := parse_exercise_mode_all_link(
                        href=str(raw.get("href", "")),
                        expected_hostname=self.hostname,
                        exercise_id=exercise_id,
                    )
                )
            ),
            None,
        )
        if mode_all_url is not None:
            self._open(mode_all_url)
            self.pages_visited += 1
            raw_links = _exercise_links(self.browser.page)
            self.browser.close_extra_pages()

        assignments: dict[str, tuple[str, str]] = {}
        for raw in raw_links:
            parsed = parse_assignment_link(
                text=str(raw.get("text", "")),
                href=str(raw.get("href", "")),
                expected_hostname=self.hostname,
                exercise_id=exercise_id,
            )
            if parsed is None:
                continue
            assignment_id, name, url = parsed
            known_name, known_url = assignments.get(assignment_id, ("", url))
            assignments[assignment_id] = (known_name or name, known_url)

        for assignment_id, (name, url) in assignments.items():
            target = FailedCrawlTarget(
                kind="assignment",
                name=name or f"Aufgabe {assignment_id}",
                url=url,
                path_parts=path_parts,
                depth=depth,
                error="",
                ilias_object_id=exercise_id,
                exercise_id=exercise_id,
                assignment_id=assignment_id,
            )
            # One broken assignment must not skip all following assignments.
            self.visit_assignment_safely(target)

    def visit_assignment_safely(self, target: FailedCrawlTarget) -> None:
        try:
            self.visit_assignment(target)
        except Exception as exc:
            if _is_transient(exc):
                self._record(_with_error(target, exc))
            else:
                logger.warning(
                    "Aufgabe '%s' konnte nicht gelesen werden (%s)",
                    target.name,
                    type(exc).__name__,
                )

    def visit_assignment(self, target: FailedCrawlTarget) -> None:
        remote_path = "/".join((*target.path_parts, target.name))
        self._open(target.url)
        self.pages_visited += 1
        assignment_links = _exercise_links(self.browser.page)
        self.browser.close_extra_pages()
        for raw in assignment_links:
            remote_file = parse_assignment_file_link(
                href=str(raw.get("href", "")),
                expected_hostname=self.hostname,
                exercise_id=target.exercise_id,
                assignment_id=target.assignment_id,
                course_name=self.course.name,
                remote_path=remote_path,
            )
            if remote_file is not None:
                self._add_file(remote_file)

    # ------------------------------------------------------------ result
    def result(self) -> CrawlResult:
        return CrawlResult(
            files=tuple(self.files),
            top_level_folders=tuple(dict.fromkeys(self.top_level_folders)),
            pages_visited=self.pages_visited,
            failed_targets=tuple(self.failed),
            container_ids=tuple(sorted(self.seen_folders | self.seen_exercises)),
        )


def _with_error(target: FailedCrawlTarget, exc: BaseException) -> FailedCrawlTarget:
    return FailedCrawlTarget(
        kind=target.kind,
        name=target.name,
        url=target.url,
        path_parts=target.path_parts,
        depth=target.depth,
        error=_describe(exc),
        ilias_object_id=target.ilias_object_id,
        exercise_id=target.exercise_id,
        assignment_id=target.assignment_id,
        ancestor_ids=target.ancestor_ids,
    )


def _root_chain(url: str) -> tuple[str, ...]:
    match = _FOLDER_PATH.fullmatch(urlsplit(url).path)
    return (match.group("id"),) if match else ()


def discover_files(
    browser: Any,
    course: CourseConfig,
    *,
    max_depth: int = 12,
    root_already_loaded: bool = False,
) -> CrawlResult:
    """Recursively crawl ILIAS routes, strictly one page at a time.

    Only a failure of the course root itself propagates. Failing subfolders,
    exercises or assignments are returned in ``failed_targets`` together with
    every file found elsewhere in the course.
    """

    crawler = _Crawler(browser, course, max_depth=max_depth)
    chain = _root_chain(course.url)
    crawler.seen_folders.update(chain)
    crawler.visit(course.url, (), 0, already_loaded=root_already_loaded, chain=chain)
    return crawler.result()


def retry_failed_crawl_targets(
    browser: Any,
    course: CourseConfig,
    failed_targets: tuple[FailedCrawlTarget, ...] | list[FailedCrawlTarget],
    *,
    max_depth: int = 12,
    known_file_ids: set[str] | None = None,
    known_container_ids: set[str] | None = None,
) -> CrawlResult:
    """Crawl exactly the given failed subtrees again – nothing else.

    Ancestors of each target and every folder handled earlier are treated as
    done, so breadcrumb or cross links never pull healthy folders back in.
    """

    crawler = _Crawler(
        browser,
        course,
        max_depth=max_depth,
        known_file_ids=known_file_ids,
        known_container_ids=known_container_ids,
    )
    crawler.seen_folders.update(_root_chain(course.url))
    for target in failed_targets:
        crawler.seen_folders.update(target.ancestor_ids)
    for target in failed_targets:
        if target.kind == "folder":
            crawler.seen_folders.add(target.ilias_object_id)
            crawler.visit_folder_safely(target)
        elif target.kind == "exercise":
            crawler.seen_exercises.add(target.exercise_id)
            crawler.visit_exercise_safely(
                RemoteFolder(
                    name=target.name,
                    url=target.url,
                    ilias_object_id=target.exercise_id or target.ilias_object_id,
                ),
                target.path_parts,
                target.depth,
            )
        elif target.kind == "assignment":
            crawler.visit_assignment_safely(target)
        else:
            logger.warning("Unbekannter Nachlade-Typ '%s' ignoriert", target.kind)
    return crawler.result()


def inspect_course_page(
    page: Any,
    course: CourseConfig,
    *,
    limit: int = 500,
) -> InspectionReport:
    """Collect visible anchor semantics without copying raw page HTML."""

    raw_links: list[dict[str, Any]] = page.locator(SELECTORS.visible_links).evaluate_all(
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
            href: element.href || element.getAttribute('href') || '',
            ariaLabel: element.getAttribute('aria-label'),
            title: element.getAttribute('title')
          }))
        """
    )

    links: list[InspectionLink] = []
    non_empty_links = [item for item in raw_links if str(item.get("href", "")).strip()]
    for index, item in enumerate(non_empty_links[:limit], start=1):
        href = sanitize_url(str(item.get("href", "")))
        text = compact_text(str(item.get("text", "")), limit=300)
        aria_label = compact_text(item.get("ariaLabel"), limit=300) or None
        title = compact_text(item.get("title"), limit=300) or None
        links.append(
            InspectionLink(
                index=index,
                text=text,
                href=href,
                aria_label=aria_label,
                title=title,
                object_id_candidate=object_id_candidate(href),
                html_excerpt=make_safe_anchor_excerpt(
                    href=href,
                    text=text,
                    aria_label=aria_label,
                    title=title,
                ),
            )
        )

    return InspectionReport.create(
        course_name=course.name,
        requested_url=sanitize_url(course.url),
        final_url=sanitize_url(page.url),
        page_title=compact_text(page.title(), limit=300),
        links=links,
        truncated=len(non_empty_links) > limit,
    )
