from pathlib import Path

from ilias_sync.database import (
    SyncDatabase,
    read_course_folders,
    read_database_status,
    read_latest_sync_summary,
)
from ilias_sync.models import DownloadedFile, RemoteFile


def test_missing_database_is_a_clean_initial_state(tmp_path: Path) -> None:
    status = read_database_status(tmp_path / "sync.db")

    assert status.exists is False
    assert status.known_files is None
    assert "Noch keine" in status.note


def test_database_tracks_download_and_remote_version(tmp_path: Path) -> None:
    path = tmp_path / "sync.db"
    local_path = tmp_path / "course" / "Folien" / "01.pdf"
    local_path.parent.mkdir(parents=True)
    local_path.write_bytes(b"pdf")
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Folien",
        filename="01",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=123&v=1",
        ilias_object_id="123",
        remote_version="1",
    )

    with SyncDatabase(path) as database:
        assert database.classify(remote, database.find(remote)) == "new"
        database.record_download(
            remote,
            DownloadedFile("01.pdf", local_path, 3, "hash"),
        )
        record = database.find(remote)
        assert database.classify(remote, record) == "unchanged"
        changed = RemoteFile(
            course_name="Kurs",
            remote_path="Folien",
            filename="01",
            download_url=remote.download_url,
            ilias_object_id="123",
            remote_version="2",
        )
        assert database.classify(changed, record) == "updated"

    status = read_database_status(path)
    assert status.known_files == 1
    assert status.last_downloaded is not None


def test_excluded_server_filename_is_cached_until_downloaded(tmp_path: Path) -> None:
    path = tmp_path / "sync.db"
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Videos",
        filename="VL01",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=44&v=1",
        ilias_object_id="44",
        remote_version="1",
    )
    with SyncDatabase(path) as database:
        database.record_excluded(remote, "VL01.mp4")
        cached = database.find_excluded(remote)
        assert cached is not None
        assert cached.server_filename == "VL01.mp4"
        assert cached.remote_version == "1"

        local_path = tmp_path / "VL01.mp4"
        local_path.write_bytes(b"video")
        database.record_download(
            remote,
            DownloadedFile("VL01.mp4", local_path, 5, "hash"),
        )
        assert database.find_excluded(remote) is None


def test_database_tracks_current_top_level_course_folders(tmp_path: Path) -> None:
    path = tmp_path / "sync.db"
    with SyncDatabase(path) as database:
        database.record_course_folders("Kurs", ("Vorlesung", "Übungen"))

    assert read_course_folders(path, "Kurs") == ("Vorlesung", "Übungen")


def test_database_touches_unchanged_files_as_one_batch(tmp_path: Path) -> None:
    path = tmp_path / "sync.db"
    remotes = tuple(
        RemoteFile(
            course_name="Kurs",
            remote_path="Folien",
            filename=f"{index}.pdf",
            download_url=f"https://ilias.example/send/{index}",
            ilias_object_id=str(index),
        )
        for index in (1, 2)
    )
    with SyncDatabase(path) as database:
        for remote in remotes:
            local_path = tmp_path / remote.filename
            local_path.write_bytes(b"pdf")
            database.record_download(
                remote,
                DownloadedFile(remote.filename, local_path, 3, "hash"),
            )
        database.touch_seen_many(remotes)

        assert all(database.find(remote) is not None for remote in remotes)


def test_database_records_downloaded_files_for_notification(tmp_path: Path) -> None:
    path = tmp_path / "sync.db"
    local_path = tmp_path / "01.pdf"
    local_path.write_bytes(b"pdf")
    remote = RemoteFile(
        course_name="Kurs",
        remote_path="Vorlesung",
        filename="01",
        download_url="https://ilias.example/ilias.php?cmd=sendfile&ref_id=1",
        ilias_object_id="1",
    )
    downloaded = DownloadedFile("01.pdf", local_path, 3, "hash")
    with SyncDatabase(path) as database:
        run_id = database.start_run()
        database.record_download(remote, downloaded)
        database.record_run_file(run_id, remote, downloaded, "new")
        database.finish_run(
            run_id,
            new_files=1,
            updated_files=0,
            skipped_files=0,
            errors=0,
        )

    summary = read_latest_sync_summary(path)
    assert summary is not None
    assert summary.new_files == 1
    assert summary.duration_seconds >= 0
    assert summary.files[0].display_path == "Kurs: Vorlesung/01.pdf"
