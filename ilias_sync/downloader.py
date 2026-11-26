"""Authenticated Playwright downloads with verified atomic placement."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote

from ilias_sync.browser import BrowserError, is_dead_target_error, wait_for_network_ready
from ilias_sync.file_filters import excluded_extension
from ilias_sync.models import DownloadedFile, RemoteFile
from ilias_sync.utils import (
    find_matching_prefixed_child,
    resolve_prefixed_path,
    safe_join,
    sanitize_filename,
)


logger = logging.getLogger(__name__)

# Indirection so tests can exercise retries without waiting.
_sleep = time.sleep

DOWNLOAD_BACKOFF_SECONDS = (1.5, 3.0, 6.0)

# ILIAS serves these with "Content-Disposition: inline". Browsers display them
# instead of emitting a download event, so they are fetched directly.
INLINE_EXTENSIONS = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".bmp", ".txt"}
)


class DownloadError(RuntimeError):
    pass


class DownloadExcluded(RuntimeError):
    def __init__(self, filename: str) -> None:
        self.filename = filename
        super().__init__(f"Dateityp ausgeschlossen: {filename}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _filename_from_disposition(header: str | None) -> str | None:
    if not header:
        return None
    encoded = re.search(r"filename\*\s*=\s*[^']*'[^']*'([^;]+)", header, re.IGNORECASE)
    if encoded:
        return unquote(encoded.group(1).strip().strip('"'))
    plain = re.search(r'filename\s*=\s*"([^"]*)"|filename\s*=\s*([^;]+)', header, re.IGNORECASE)
    if plain:
        return (plain.group(1) or plain.group(2) or "").strip() or None
    return None


class _InlineDownload:
    """Download-like wrapper for files ILIAS sends with 'inline' disposition.

    Browsers render inline images or PDFs in a tab instead of emitting a
    download event, so the file is fetched through the authenticated context.
    """

    def __init__(self, response: Any) -> None:
        self._body: bytes | None = response.body()
        self.suggested_filename = _filename_from_disposition(
            response.headers.get("content-disposition")
        )

    def save_as(self, path: Path) -> None:
        assert self._body is not None
        Path(path).write_bytes(self._body)

    def failure(self) -> None:
        return None

    def cancel(self) -> None:
        self._body = None

    def delete(self) -> None:
        self._body = None


def _fetch_inline(
    browser: Any, remote: RemoteFile
) -> tuple[_InlineDownload | None, str]:
    """Return the file (and otherwise a reason) via the authenticated context."""

    timeout = max(60_000, int(getattr(browser, "timeout_ms", 30_000)) * 2)
    try:
        response = browser.page.context.request.get(remote.download_url, timeout=timeout)
    except Exception as exc:
        return None, type(exc).__name__
    if not response.ok:
        return None, f"HTTP {getattr(response, 'status', '?')}"
    content_type = (response.headers.get("content-type") or "").lower()
    disposition = response.headers.get("content-disposition")
    # An HTML answer without a filename is a login or error page, not a file.
    if content_type.startswith("text/html") and not disposition:
        return None, "HTML-Seite statt Datei"
    try:
        return _InlineDownload(response), ""
    except Exception as exc:
        return None, type(exc).__name__


def _is_inline_media(filename: str) -> bool:
    return Path(filename).suffix.casefold() in INLINE_EXTENSIONS


def _start_browser_download(browser: Any, remote: RemoteFile) -> Any:
    page = browser.page
    with page.expect_download(timeout=browser.timeout_ms) as download_info:
        page.evaluate(
            """
            (url) => {
              const anchor = document.createElement('a');
              anchor.href = url;
              // Same-origin + download attribute: save instead of display.
              anchor.setAttribute('download', '');
              anchor.style.display = 'none';
              document.body.appendChild(anchor);
              anchor.click();
              anchor.remove();
            }
            """,
            remote.download_url,
        )
    return download_info.value


def _obtain_download(browser: Any, remote: RemoteFile) -> Any:
    """Start the download, using the fast direct fetch for inline media."""

    if _is_inline_media(remote.filename):
        # Images would otherwise wait the full download timeout (30 s) for an
        # event that never comes before falling back to a direct fetch.
        download, _reason = _fetch_inline(browser, remote)
        if download is not None:
            return download
    try:
        return _start_browser_download(browser, remote)
    except Exception as exc:
        browser.close_extra_pages()
        download, reason = _fetch_inline(browser, remote)
        if download is None:
            detail = type(exc).__name__ if not reason else f"{type(exc).__name__}; {reason}"
            error = DownloadError(f"Download konnte nicht gestartet werden ({detail})")
            error.dead_target = is_dead_target_error(exc)  # type: ignore[attr-defined]
            raise error from None
        return download


def _target_directory(course_root: Path, remote_path: str) -> Path:
    if not remote_path:
        return course_root.resolve(strict=False)
    current = course_root.resolve(strict=False)
    for part in Path(remote_path).parts:
        current = find_matching_prefixed_child(current, sanitize_filename(part))
    return current


def _collision_safe_target(
    target: Path,
    *,
    object_id: str | None,
    downloaded_hash: str,
    replace_path: Path | None,
) -> tuple[Path, bool]:
    """Return target and whether an identical existing file can be reused."""

    prefixed = find_matching_prefixed_child(target.parent, target.name)
    effective_target = prefixed if prefixed.exists() else target

    effective_replace = (
        resolve_prefixed_path(replace_path) if replace_path is not None else None
    )

    if not effective_target.exists() or (
        effective_replace is not None and effective_target == effective_replace
    ):
        return effective_target, False
    try:
        if sha256_file(effective_target) == downloaded_hash:
            return effective_target, True
    except OSError:
        pass
    suffix = effective_target.suffix
    label = object_id or downloaded_hash[:8]
    return effective_target.with_name(f"{effective_target.stem} ({label}){suffix}"), False


def download_remote_file(
    browser: Any,
    remote: RemoteFile,
    *,
    course_root: Path,
    replace_path: Path | None = None,
    excluded_extensions: tuple[str, ...] = (),
) -> DownloadedFile:
    """Download fully, hash, stage on the target filesystem, then replace."""

    if excluded_extension(remote.filename, excluded_extensions):
        raise DownloadExcluded(remote.filename)

    download = _obtain_download(browser, remote)

    filename = sanitize_filename(download.suggested_filename or remote.filename)
    if excluded_extension(filename, excluded_extensions):
        # ILIAS sometimes omits the extension from the visible link text. The
        # server's suggested filename is then the earliest reliable signal.
        try:
            download.cancel()
        except Exception:
            pass
        try:
            download.delete()
        except Exception:
            pass
        browser.close_extra_pages()
        raise DownloadExcluded(filename)
    source_path = browser.downloads_dir / f"{uuid.uuid4().hex}.download"
    try:
        try:
            download.save_as(source_path)
            failure = download.failure()
        except OSError:
            raise
        except Exception as exc:
            # e.g. the connection dropped mid-transfer ("canceled")
            raise DownloadError(f"Download abgebrochen ({type(exc).__name__})") from None
        if failure:
            raise DownloadError("ILIAS meldet einen unvollständigen Download")
        size = source_path.stat().st_size
        content_hash = sha256_file(source_path)
        target_dir = _target_directory(course_root, remote.remote_path)
        target_dir.mkdir(parents=True, exist_ok=True)
        target, reuse_existing = _collision_safe_target(
            target_dir / filename,
            object_id=remote.ilias_object_id,
            downloaded_hash=content_hash,
            replace_path=replace_path,
        )
        if reuse_existing:
            return DownloadedFile(filename, target, size, content_hash)

        descriptor, staging_name = tempfile.mkstemp(
            dir=target_dir,
            prefix=".ilias-sync-",
            suffix=".part",
        )
        os.close(descriptor)
        try:
            try:
                # On the same filesystem, moving the completed download avoids
                # copying large videos a second time into Google Drive.
                os.replace(source_path, staging_name)
            except OSError:
                # CloudStorage can be a separate filesystem or disallow a move
                # into its provider directory. Keep the safe copy fallback.
                with source_path.open("rb") as source, open(staging_name, "wb") as staging:
                    shutil.copyfileobj(source, staging, length=1024 * 1024)
                    staging.flush()
                    os.fsync(staging.fileno())
            os.chmod(staging_name, 0o600)
            os.replace(staging_name, target)
        finally:
            try:
                os.unlink(staging_name)
            except FileNotFoundError:
                pass
        return DownloadedFile(filename, target, size, content_hash)
    except DownloadError:
        raise
    except OSError as exc:
        raise DownloadError(f"Download konnte nicht sicher abgelegt werden: {exc}") from None
    finally:
        try:
            source_path.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            download.delete()
        except Exception:
            pass
        browser.close_extra_pages()


def download_remote_file_with_retry(
    browser: Any,
    remote: RemoteFile,
    *,
    max_attempts: int = 3,
    on_retry: Callable[[str], None] | None = None,
    download: Callable[..., DownloadedFile] | None = None,
    home_url: str | None = None,
    **kwargs: Any,
) -> DownloadedFile:
    """Retry exactly this one file on transient download errors.

    ``DownloadExcluded`` is never retried. Before each new attempt the network
    is awaited and a broken tab is replaced, so a short WLAN drop does not
    turn into a permanent sync error.
    """

    fetch = download or download_remote_file
    attempts = max(1, max_attempts)
    for attempt in range(1, attempts + 1):
        try:
            return fetch(browser, remote, **kwargs)
        except DownloadError as exc:
            if attempt >= attempts:
                raise
            notice = (
                f"↻ {remote.filename}: {exc} – lade nur diese Datei erneut "
                f"({attempt + 1}/{attempts})"
            )
            logger.warning(notice)
            if on_retry is not None:
                on_retry(notice)
            if not wait_for_network_ready(remote.download_url, on_wait=on_retry):
                raise
            try:
                if getattr(exc, "dead_target", False) and callable(getattr(browser, "restart", None)):
                    browser.restart()
                if home_url and callable(getattr(browser, "navigate", None)):
                    # Downloads start from a same-origin ILIAS page.
                    browser.navigate(home_url)
            except BrowserError as heal_error:
                raise DownloadError(str(heal_error)) from None
            _sleep(DOWNLOAD_BACKOFF_SECONDS[min(attempt - 1, len(DOWNLOAD_BACKOFF_SECONDS) - 1)])
    raise AssertionError("unreachable")


def cleanup_stale_temp_downloads(directory: Path, *, max_age_seconds: float = 3600.0) -> int:
    """Remove download leftovers of crashed or cancelled runs from the temp dir."""

    if not directory.is_dir():
        return 0
    cutoff = time.time() - max_age_seconds
    removed = 0
    for entry in directory.iterdir():
        try:
            if entry.stat().st_mtime > cutoff:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink()
            removed += 1
        except OSError:
            continue
    if removed:
        logger.info("%d verwaiste temporäre Downloads entfernt", removed)
    return removed
