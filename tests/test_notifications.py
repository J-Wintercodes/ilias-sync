from ilias_sync.database import SyncRunFile, SyncRunSummary
from ilias_sync.notifications import format_duration, format_sync_notification


def test_notification_lists_new_and_updated_files() -> None:
    summary = SyncRunSummary(
        run_id=1,
        new_files=2,
        updated_files=1,
        skipped_files=4,
        errors=0,
        duration_seconds=153,
        files=(
            SyncRunFile("new", "Kurs", "Vorlesung", "01.pdf"),
            SyncRunFile("new", "Kurs", "Übung", "Blatt01.pdf"),
            SyncRunFile("updated", "Kurs", "", "Plan.txt"),
        ),
    )

    title, message = format_sync_notification(summary)

    assert title == "ILIAS Sync – 2 neu, 1 aktualisiert"
    assert "Neu: Kurs: Vorlesung/01.pdf" in message
    assert "Aktualisiert: Kurs: Plan.txt" in message
    assert "Dauer: 2 Min. 33 Sek." in message


def test_notification_reports_no_changes() -> None:
    summary = SyncRunSummary(1, 0, 0, 10, 0, 22.6, ())

    title, message = format_sync_notification(summary)

    assert title == "ILIAS Sync – keine Änderungen"
    assert message == "Keine neuen oder geänderten Dateien.\nDauer: 23 Sek."


def test_notification_limits_long_file_lists() -> None:
    files = tuple(
        SyncRunFile("new", "Kurs", "", f"{index}.pdf") for index in range(8)
    )
    summary = SyncRunSummary(1, 8, 0, 0, 0, 3_661, files)

    _title, message = format_sync_notification(summary, max_items=5)

    assert "… und 3 weitere Dateien" in message
    assert "Dauer: 1 Std. 1 Min. 1 Sek." in message


def test_duration_formatter_handles_sub_minute_runs() -> None:
    assert format_duration(0.4) == "0 Sek."
    assert format_duration(59.6) == "1 Min."
