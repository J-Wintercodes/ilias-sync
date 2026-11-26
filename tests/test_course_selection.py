from ilias_sync.course_selection import apply_download_selection
from ilias_sync.models import CourseConfig, DiscoveredCourse


def course(name: str, url: str, *, enabled: bool) -> CourseConfig:
    return CourseConfig(name=name, url=url, target_folder=name, enabled=enabled)


def discovered(name: str, object_id: str) -> DiscoveredCourse:
    return DiscoveredCourse(
        name=name,
        url=f"https://ilias.uni-mannheim.de/goto.php/crs/{object_id}",
        object_type="course",
        object_id=object_id,
    )


def test_applies_multiple_course_choices_at_once() -> None:
    first = discovered("Formale Grundlagen", "101")
    second = discovered("Programmierung", "102")
    configured = (
        course(first.name, first.url, enabled=False),
        course("Manuell", "https://example.edu/manual", enabled=True),
    )

    result = apply_download_selection(
        configured,
        (first, second),
        {first.url, second.url},
    )

    assert [item.enabled for item in result] == [True, True, True]
    assert result[2].name == "Programmierung"


def test_unchecks_discovered_but_preserves_manual_course() -> None:
    first = discovered("Formale Grundlagen", "101")
    configured = (
        course(first.name, first.url, enabled=True),
        course("Manuell", "https://example.edu/manual", enabled=True),
    )

    result = apply_download_selection(configured, (first,), set())

    assert result[0].enabled is False
    assert result[1].enabled is True


def test_new_duplicate_name_gets_stable_object_suffix() -> None:
    item = discovered("Programmierung", "102")
    configured = (
        course("Programmierung", "https://example.edu/other", enabled=True),
    )

    result = apply_download_selection(configured, (item,), {item.url})

    assert result[-1].name == "Programmierung (102)"
