# -*- coding: utf-8 -*-
from pathlib import Path
import pytest
from ilias_sync.utils import find_matching_prefixed_child, resolve_prefixed_path
from ilias_sync.downloader import _target_directory, _collision_safe_target, sha256_file
from ilias_sync.database import SyncDatabase, FileRecord
from ilias_sync.models import RemoteFile

def test_find_matching_prefixed_child(tmp_path: Path):
    folder_done = tmp_path / "☑️ W01"
    folder_done.mkdir()

    # Asking for "W01" should return the existing "☑️ W01"
    found = find_matching_prefixed_child(tmp_path, "W01")
    assert found == folder_done

    # Asking for "W02" (non-existent) should return fallback "tmp_path / W02"
    not_found = find_matching_prefixed_child(tmp_path, "W02")
    assert not_found == tmp_path / "W02"

def test_resolve_prefixed_path(tmp_path: Path):
    w01 = tmp_path / "☑️ W01"
    w01.mkdir()
    pdf = w01 / "ub01.pdf"
    pdf.write_text("content", encoding="utf-8")

    # Path without prefix should resolve to the prefixed folder
    unprefixed_path = tmp_path / "W01" / "ub01.pdf"
    resolved = resolve_prefixed_path(unprefixed_path)
    assert resolved == pdf
    assert resolved.is_file()

def test_target_directory_uses_prefixed_folder(tmp_path: Path):
    dateien = tmp_path / "Dateien"
    dateien.mkdir()
    w01 = dateien / "☑️ W01"
    w01.mkdir()

    # _target_directory for remote_path "Dateien/W01" should point to "Dateien/☑️ W01"
    target_dir = _target_directory(tmp_path, "Dateien/W01")
    assert target_dir == w01

def test_collision_safe_target_reuses_prefixed_file(tmp_path: Path):
    target = tmp_path / "ub01.pdf"
    prefixed_target = tmp_path / "⬜ ub01.pdf"
    prefixed_target.write_text("hello world", encoding="utf-8")
    content_hash = sha256_file(prefixed_target)

    # When target is unprefixed "ub01.pdf", it should find "⬜ ub01.pdf" and reuse it
    reused_path, can_reuse = _collision_safe_target(
        target,
        object_id="12345",
        downloaded_hash=content_hash,
        replace_path=None
    )
    assert can_reuse is True
    assert reused_path == prefixed_target

def test_classify_detects_prefixed_file_as_unchanged(tmp_path: Path):
    dateien = tmp_path / "Dateien"
    dateien.mkdir()
    w01 = dateien / "☑️ W01"
    w01.mkdir()
    pdf = w01 / "ub01.pdf"
    pdf.write_text("data", encoding="utf-8")

    remote = RemoteFile(
        course_name="PI1",
        remote_path="Dateien/W01",
        filename="ub01.pdf",
        download_url="https://example.com/file",
        ilias_object_id="101",
        remote_version="1",
        file_size=len("data")
    )

    # Record stored with original unprefixed path
    record = FileRecord(
        id=1,
        stable_key="key",
        local_path=tmp_path / "Dateien" / "W01" / "ub01.pdf",
        remote_version="1",
        remote_path="Dateien/W01",
        filename="ub01.pdf"
    )

    classification = SyncDatabase.classify(remote, record)
    assert classification == "unchanged"
