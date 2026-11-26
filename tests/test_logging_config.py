from pathlib import Path

import pytest

from ilias_sync.logging_config import rotate_auxiliary_logs


def test_auxiliary_logs_are_rotated_and_bounded(tmp_path: Path) -> None:
    current = tmp_path / "menubar.stderr.log"
    previous = tmp_path / "menubar.stderr.log.1"
    oldest = tmp_path / "menubar.stderr.log.2"
    current.write_text("AAAA-current", encoding="utf-8")
    previous.write_text("BBBB-previous", encoding="utf-8")
    oldest.write_text("CCCC-oldest", encoding="utf-8")

    rotate_auxiliary_logs(tmp_path, max_bytes=5, backup_count=2)

    assert not current.exists()
    assert previous.read_text(encoding="utf-8") == "rrent"
    assert oldest.read_text(encoding="utf-8") == "vious"
    assert previous.stat().st_size <= 5
    assert oldest.stat().st_size <= 5


@pytest.mark.parametrize("max_bytes, backup_count", [(0, 2), (5, 0)])
def test_auxiliary_log_rotation_rejects_invalid_limits(
    tmp_path: Path,
    max_bytes: int,
    backup_count: int,
) -> None:
    with pytest.raises(ValueError):
        rotate_auxiliary_logs(
            tmp_path,
            max_bytes=max_bytes,
            backup_count=backup_count,
        )
