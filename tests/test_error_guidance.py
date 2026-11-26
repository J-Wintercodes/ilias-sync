import pytest

from ilias_sync.error_guidance import classify_job_error


@pytest.mark.parametrize(
    ("output", "expected_action", "expected_title"),
    [
        ("Zielordner fehlt: /Volumes/Drive", "choose_target", "Speicherort"),
        (
            "Session ist für diesen Kurs nicht gültig; bitte erneut anmelden",
            "login",
            "Anmeldung",
        ),
        ("Zeitueberschreitung beim Oeffnen", "retry", "nicht erreichbar"),
        ("Kurs konnte nicht geprüft werden: HTTP-Status 404", "refresh_courses", "Kurs"),
        ("Download konnte nicht gestartet werden", "retry", "Datei"),
        (
            "Die Anmeldung hat ungewöhnlich viele Browser-Tabs geöffnet",
            "login",
            "Anmeldeschleife",
        ),
    ],
)
def test_classifies_common_failures(
    output: str,
    expected_action: str,
    expected_title: str,
) -> None:
    guidance = classify_job_error(output, job_label="Synchronisation")

    assert guidance.action == expected_action
    assert expected_title in guidance.title


def test_unknown_failure_can_be_retried_without_exposing_raw_output() -> None:
    guidance = classify_job_error("Internal detail 123", job_label="Synchronisation")

    assert guidance.action == "retry"
    assert "Internal detail" not in guidance.message
