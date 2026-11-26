from pathlib import Path

from ilias_sync.course_catalog import (
    parse_membership_link,
    read_course_catalog,
    write_course_catalog,
)


def test_parses_mannheim_course_and_group_routes() -> None:
    course = parse_membership_link(
        text="Beispielkurs [V]",
        href="https://ilias.uni-mannheim.de/goto.php/crs/123456",
        expected_hostname="ilias.uni-mannheim.de",
    )
    group = parse_membership_link(
        text="Tutorium",
        href="https://ilias.uni-mannheim.de/goto.php/grp/654321",
        expected_hostname="ilias.uni-mannheim.de",
    )

    assert course is not None
    assert course.object_type == "course"
    assert course.object_id == "123456"
    assert group is not None
    assert group.object_type == "group"


def test_ignores_unrelated_and_external_links() -> None:
    assert (
        parse_membership_link(
            text="Kalender",
            href="https://ilias.uni-mannheim.de/ilias.php?cmd=calendar",
            expected_hostname="ilias.uni-mannheim.de",
        )
        is None
    )
    assert (
        parse_membership_link(
            text="Fremder Kurs",
            href="https://example.org/goto.php/crs/123",
            expected_hostname="ilias.uni-mannheim.de",
        )
        is None
    )


def test_catalog_round_trip(tmp_path: Path) -> None:
    discovered = parse_membership_link(
        text="Programmierung",
        href="https://ilias.example.edu/goto.php/crs/42",
        expected_hostname="ilias.example.edu",
    )
    assert discovered is not None
    path = tmp_path / "courses.json"

    write_course_catalog(path, [discovered])

    assert read_course_catalog(path) == (discovered,)
