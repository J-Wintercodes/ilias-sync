"""SQLite state for stable ILIAS delta synchronization."""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ilias_sync.models import DownloadedFile, RemoteFile
from ilias_sync.utils import ensure_private_directory, resolve_prefixed_path


@dataclass(frozen=True, slots=True)
class DatabaseStatus:
    exists: bool
    known_files: int | None
    last_downloaded: str | None
    last_sync: str | None
    last_errors: tuple[str, ...]
    note: str


@dataclass(frozen=True, slots=True)
class FileRecord:
    id: int
    stable_key: str
    local_path: Path
    remote_version: str | None
    remote_path: str
    filename: str


@dataclass(frozen=True, slots=True)
class ExcludedRecord:
    remote_filename: str
    server_filename: str
    remote_path: str
    remote_version: str | None


@dataclass(frozen=True, slots=True)
class SyncRunFile:
    change_type: str
    course_name: str
    remote_path: str
    filename: str

    @property
    def display_path(self) -> str:
        relative = "/".join(
            part for part in (self.remote_path, self.filename) if part
        )
        return f"{self.course_name}: {relative}"


@dataclass(frozen=True, slots=True)
class SyncRunSummary:
    run_id: int
    new_files: int
    updated_files: int
    skipped_files: int
    errors: int
    duration_seconds: float
    files: tuple[SyncRunFile, ...]


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def stable_key(remote: RemoteFile) -> str:
    if remote.ilias_object_id:
        return f"object:{remote.ilias_object_id}"
    fallback = "\0".join(
        (remote.download_url, remote.remote_path, remote.filename)
    ).encode("utf-8")
    return f"fallback:{hashlib.sha256(fallback).hexdigest()}"


class SyncDatabase:
    def __init__(self, path: Path, *, writable: bool = True) -> None:
        self.path = path
        self.writable = writable
        self.connection: sqlite3.Connection | None = None
        if writable:
            ensure_private_directory(path.parent)
            self.connection = sqlite3.connect(path)
            try:
                path.chmod(0o600)
            except OSError:
                pass
            self.connection.row_factory = sqlite3.Row
            self._create_schema()
        elif path.is_file():
            self.connection = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
            self.connection.row_factory = sqlite3.Row

    def _create_schema(self) -> None:
        assert self.connection is not None
        self.connection.executescript(
            """
            PRAGMA journal_mode = WAL;
            PRAGMA foreign_keys = ON;

            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY,
                course_name TEXT NOT NULL,
                stable_key TEXT NOT NULL,
                ilias_object_id TEXT,
                remote_path TEXT NOT NULL,
                filename TEXT NOT NULL,
                download_url TEXT NOT NULL,
                local_path TEXT NOT NULL,
                file_size INTEGER,
                remote_modified TEXT,
                remote_version TEXT,
                content_hash TEXT,
                first_seen TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                last_downloaded TEXT NOT NULL,
                UNIQUE(course_name, stable_key)
            );

            CREATE TABLE IF NOT EXISTS excluded_files (
                course_name TEXT NOT NULL,
                stable_key TEXT NOT NULL,
                remote_filename TEXT NOT NULL,
                server_filename TEXT NOT NULL,
                remote_path TEXT NOT NULL,
                remote_version TEXT,
                last_seen TEXT NOT NULL,
                PRIMARY KEY(course_name, stable_key)
            );

            CREATE TABLE IF NOT EXISTS sync_runs (
                id INTEGER PRIMARY KEY,
                started_at TEXT NOT NULL,
                finished_at TEXT,
                status TEXT NOT NULL,
                new_files INTEGER NOT NULL DEFAULT 0,
                updated_files INTEGER NOT NULL DEFAULT 0,
                skipped_files INTEGER NOT NULL DEFAULT 0,
                errors INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS sync_errors (
                id INTEGER PRIMARY KEY,
                run_id INTEGER,
                occurred_at TEXT NOT NULL,
                course_name TEXT,
                message TEXT NOT NULL,
                FOREIGN KEY(run_id) REFERENCES sync_runs(id)
            );

            CREATE TABLE IF NOT EXISTS course_folders (
                course_name TEXT NOT NULL,
                folder_name TEXT NOT NULL,
                last_seen TEXT NOT NULL,
                PRIMARY KEY(course_name, folder_name)
            );

            CREATE TABLE IF NOT EXISTS sync_run_files (
                id INTEGER PRIMARY KEY,
                run_id INTEGER NOT NULL,
                change_type TEXT NOT NULL CHECK(change_type IN ('new', 'updated')),
                course_name TEXT NOT NULL,
                remote_path TEXT NOT NULL,
                filename TEXT NOT NULL,
                local_path TEXT NOT NULL,
                FOREIGN KEY(run_id) REFERENCES sync_runs(id)
            );
            """
        )
        self.connection.commit()

    def close(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def __enter__(self) -> "SyncDatabase":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def find(self, remote: RemoteFile) -> FileRecord | None:
        if self.connection is None:
            return None
        try:
            row = self.connection.execute(
                """
                SELECT id, stable_key, local_path, remote_version, remote_path, filename
                FROM files WHERE course_name = ? AND stable_key = ?
                """,
                (remote.course_name, stable_key(remote)),
            ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        raw_path = Path(row["local_path"])
        resolved = resolve_prefixed_path(raw_path)
        effective_path = resolved if resolved.exists() else raw_path
        return FileRecord(
            id=int(row["id"]),
            stable_key=str(row["stable_key"]),
            local_path=effective_path,
            remote_version=row["remote_version"],
            remote_path=str(row["remote_path"]),
            filename=str(row["filename"]),
        )

    def find_excluded(self, remote: RemoteFile) -> ExcludedRecord | None:
        if self.connection is None:
            return None
        try:
            row = self.connection.execute(
                """
                SELECT remote_filename, server_filename, remote_path, remote_version
                FROM excluded_files WHERE course_name = ? AND stable_key = ?
                """,
                (remote.course_name, stable_key(remote)),
            ).fetchone()
        except sqlite3.Error:
            return None
        if row is None:
            return None
        return ExcludedRecord(
            remote_filename=str(row["remote_filename"]),
            server_filename=str(row["server_filename"]),
            remote_path=str(row["remote_path"]),
            remote_version=row["remote_version"],
        )

    def record_excluded(self, remote: RemoteFile, server_filename: str) -> None:
        if not self.writable or self.connection is None:
            return
        self.connection.execute(
            """
            INSERT INTO excluded_files (
                course_name, stable_key, remote_filename, server_filename,
                remote_path, remote_version, last_seen
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(course_name, stable_key) DO UPDATE SET
                remote_filename = excluded.remote_filename,
                server_filename = excluded.server_filename,
                remote_path = excluded.remote_path,
                remote_version = excluded.remote_version,
                last_seen = excluded.last_seen
            """,
            (
                remote.course_name,
                stable_key(remote),
                remote.filename,
                server_filename,
                remote.remote_path,
                remote.remote_version,
                utc_now(),
            ),
        )
        self.connection.commit()

    @staticmethod
    def classify(remote: RemoteFile, record: FileRecord | None) -> str:
        if record is None:
            return "new"
        effective_path = resolve_prefixed_path(record.local_path)
        if not effective_path.is_file():
            return "updated"
        if remote.remote_version and remote.remote_version != record.remote_version:
            return "updated"
        if remote.remote_path != record.remote_path:
            return "updated"
        return "unchanged"

    def touch_seen(self, remote: RemoteFile) -> None:
        self.touch_seen_many((remote,))

    def touch_seen_many(self, remotes: tuple[RemoteFile, ...] | list[RemoteFile]) -> None:
        """Update unchanged files in one local SQLite transaction."""

        if not self.writable or self.connection is None:
            return
        now = utc_now()
        rows = [
            (now, remote.course_name, stable_key(remote))
            for remote in remotes
        ]
        if not rows:
            return
        with self.connection:
            self.connection.executemany(
                "UPDATE files SET last_seen = ? WHERE course_name = ? AND stable_key = ?",
                rows,
            )

    def record_download(self, remote: RemoteFile, downloaded: DownloadedFile) -> None:
        if not self.writable or self.connection is None:
            return
        now = utc_now()
        self.connection.execute(
            """
            INSERT INTO files (
                course_name, stable_key, ilias_object_id, remote_path, filename,
                download_url, local_path, file_size, remote_modified,
                remote_version, content_hash, first_seen, last_seen, last_downloaded
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(course_name, stable_key) DO UPDATE SET
                ilias_object_id = excluded.ilias_object_id,
                remote_path = excluded.remote_path,
                filename = excluded.filename,
                download_url = excluded.download_url,
                local_path = excluded.local_path,
                file_size = excluded.file_size,
                remote_modified = excluded.remote_modified,
                remote_version = excluded.remote_version,
                content_hash = excluded.content_hash,
                last_seen = excluded.last_seen,
                last_downloaded = excluded.last_downloaded
            """,
            (
                remote.course_name,
                stable_key(remote),
                remote.ilias_object_id,
                remote.remote_path,
                downloaded.filename,
                remote.download_url,
                str(downloaded.local_path),
                downloaded.file_size,
                remote.remote_modified,
                remote.remote_version,
                downloaded.content_hash,
                now,
                now,
                now,
            ),
        )
        self.connection.execute(
            "DELETE FROM excluded_files WHERE course_name = ? AND stable_key = ?",
            (remote.course_name, stable_key(remote)),
        )
        self.connection.commit()

    def record_course_folders(self, course_name: str, folder_names: tuple[str, ...]) -> None:
        if not self.writable or self.connection is None:
            return
        now = utc_now()
        with self.connection:
            self.connection.execute(
                "DELETE FROM course_folders WHERE course_name = ?",
                (course_name,),
            )
            self.connection.executemany(
                """
                INSERT INTO course_folders (course_name, folder_name, last_seen)
                VALUES (?, ?, ?)
                """,
                ((course_name, name, now) for name in folder_names),
            )

    def record_run_file(
        self,
        run_id: int | None,
        remote: RemoteFile,
        downloaded: DownloadedFile,
        change_type: str,
    ) -> None:
        if not self.writable or self.connection is None or run_id is None:
            return
        if change_type not in {"new", "updated"}:
            raise ValueError("change_type muss 'new' oder 'updated' sein")
        self.connection.execute(
            """
            INSERT INTO sync_run_files (
                run_id, change_type, course_name, remote_path, filename, local_path
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                change_type,
                remote.course_name,
                remote.remote_path,
                downloaded.filename,
                str(downloaded.local_path),
            ),
        )
        self.connection.commit()

    def start_run(self) -> int | None:
        if not self.writable or self.connection is None:
            return None
        # Runs of a killed or crashed process stay "running" forever. Only one
        # sync can use the browser profile at a time, so they are finished.
        self.connection.execute(
            """
            UPDATE sync_runs SET status = 'aborted', finished_at = ?
            WHERE status = 'running' AND finished_at IS NULL
            """,
            (utc_now(),),
        )
        cursor = self.connection.execute(
            "INSERT INTO sync_runs (started_at, status) VALUES (?, 'running')",
            (utc_now(),),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def record_error(self, run_id: int | None, course_name: str, message: str) -> None:
        if not self.writable or self.connection is None:
            return
        self.connection.execute(
            """
            INSERT INTO sync_errors (run_id, occurred_at, course_name, message)
            VALUES (?, ?, ?, ?)
            """,
            (run_id, utc_now(), course_name, message[:1000]),
        )
        self.connection.commit()

    def finish_run(
        self,
        run_id: int | None,
        *,
        new_files: int,
        updated_files: int,
        skipped_files: int,
        errors: int,
    ) -> None:
        if not self.writable or self.connection is None or run_id is None:
            return
        status = "success" if errors == 0 else "partial"
        self.connection.execute(
            """
            UPDATE sync_runs SET finished_at = ?, status = ?, new_files = ?,
                updated_files = ?, skipped_files = ?, errors = ?
            WHERE id = ?
            """,
            (
                utc_now(),
                status,
                new_files,
                updated_files,
                skipped_files,
                errors,
                run_id,
            ),
        )
        self.connection.commit()


def read_database_status(path: Path) -> DatabaseStatus:
    if not path.is_file():
        return DatabaseStatus(
            exists=False,
            known_files=None,
            last_downloaded=None,
            last_sync=None,
            last_errors=(),
            note="Noch keine Synchronisation ausgeführt",
        )

    uri = f"file:{path.resolve()}?mode=ro"
    try:
        with sqlite3.connect(uri, uri=True) as connection:
            table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'files'"
            ).fetchone()
            if table is None:
                return DatabaseStatus(True, None, None, None, (), "Tabelle 'files' fehlt")
            count = int(connection.execute("SELECT COUNT(*) FROM files").fetchone()[0])
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(files)").fetchall()
            }
            last_downloaded = None
            if "last_downloaded" in columns:
                row = connection.execute("SELECT MAX(last_downloaded) FROM files").fetchone()
                last_downloaded = row[0] if row else None
            last_sync = None
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_runs'"
            ).fetchone():
                row = connection.execute(
                    "SELECT MAX(finished_at) FROM sync_runs WHERE finished_at IS NOT NULL"
                ).fetchone()
                last_sync = row[0] if row else None
            last_errors: tuple[str, ...] = ()
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_errors'"
            ).fetchone():
                last_errors = tuple(
                    str(row[0])
                    for row in connection.execute(
                        "SELECT message FROM sync_errors ORDER BY id DESC LIMIT 3"
                    ).fetchall()
                )
            return DatabaseStatus(
                True,
                count,
                last_downloaded,
                last_sync,
                last_errors,
                "Datenbank lesbar",
            )
    except sqlite3.Error:
        return DatabaseStatus(
            True, None, None, None, (), "Datenbank kann nicht gelesen werden"
        )


def read_course_folders(path: Path, course_name: str) -> tuple[str, ...]:
    """Return known top-level folders without modifying the sync database."""

    if not path.is_file():
        return ()
    try:
        with sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True) as connection:
            has_catalog = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='course_folders'
                """
            ).fetchone()
            names: set[str] = set()
            if has_catalog:
                names.update(
                    str(row[0])
                    for row in connection.execute(
                        """
                        SELECT folder_name FROM course_folders
                        WHERE course_name = ? ORDER BY folder_name COLLATE NOCASE
                        """,
                        (course_name,),
                    ).fetchall()
                )
            if not names:
                rows = connection.execute(
                    "SELECT DISTINCT remote_path FROM files WHERE course_name = ?",
                    (course_name,),
                ).fetchall()
                names.update(
                    str(row[0]).split("/", 1)[0]
                    for row in rows
                    if str(row[0]).strip()
                )
            return tuple(sorted(names, key=str.casefold))
    except sqlite3.Error:
        return ()


def read_latest_sync_summary(path: Path) -> SyncRunSummary | None:
    if not path.is_file():
        return None
    try:
        with sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True) as connection:
            row = connection.execute(
                """
                SELECT id, new_files, updated_files, skipped_files, errors,
                    MAX(0, (julianday(finished_at) - julianday(started_at)) * 86400.0)
                FROM sync_runs
                WHERE finished_at IS NOT NULL
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
            if row is None:
                return None
            run_id = int(row[0])
            has_items = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type='table' AND name='sync_run_files'
                """
            ).fetchone()
            files: tuple[SyncRunFile, ...] = ()
            if has_items:
                files = tuple(
                    SyncRunFile(
                        change_type=str(item[0]),
                        course_name=str(item[1]),
                        remote_path=str(item[2]),
                        filename=str(item[3]),
                    )
                    for item in connection.execute(
                        """
                        SELECT change_type, course_name, remote_path, filename
                        FROM sync_run_files WHERE run_id = ? ORDER BY id
                        """,
                        (run_id,),
                    ).fetchall()
                )
            return SyncRunSummary(
                run_id=run_id,
                new_files=int(row[1]),
                updated_files=int(row[2]),
                skipped_files=int(row[3]),
                errors=int(row[4]),
                duration_seconds=float(row[5] or 0.0),
                files=files,
            )
    except sqlite3.Error:
        return None
