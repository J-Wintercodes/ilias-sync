from ilias_sync.crawler import (
    discover_files,
    parse_file_link,
    parse_folder_link,
    should_visit_top_level_folder,
)
from ilias_sync.models import CourseConfig


class _FakeLocator:
    def __init__(self, browser) -> None:
        self.browser = browser

    def evaluate_all(self, _script: str):
        return self.browser.links_by_url[self.browser.current_url]


class _FakePage:
    def __init__(self, browser) -> None:
        self.browser = browser

    def locator(self, _selector: str) -> _FakeLocator:
        return _FakeLocator(self.browser)


class _FakeBrowser:
    def __init__(self, root_url: str, links_by_url: dict[str, list[dict[str, str]]]) -> None:
        self.current_url = root_url
        self.links_by_url = links_by_url
        self.navigations: list[str] = []
        self.page = _FakePage(self)

    def navigate(self, url: str) -> None:
        self.navigations.append(url)
        self.current_url = url

    def close_extra_pages(self) -> None:
        return None


def test_parse_observed_ilias_folder_route() -> None:
    folder = parse_folder_link(
        text="Vorlesungsfolien",
        href="https://ilias.uni-mannheim.de/goto.php/fold/123457",
        expected_hostname="ilias.uni-mannheim.de",
    )

    assert folder is not None
    assert folder.ilias_object_id == "123457"
    assert folder.name == "Vorlesungsfolien"


def test_parse_observed_ilias_file_route() -> None:
    remote = parse_file_link(
        text="01_einfuehrung",
        href=(
            "https://ilias.uni-mannheim.de/ilias.php?baseClass=ilrepositorygui"
            "&cmdNode=yt%3Ao5&cmdClass=ilObjFileGUI&cmd=sendfile&ref_id=42&v=3"
        ),
        expected_hostname="ilias.uni-mannheim.de",
        course_name="Formale Grundlagen",
        remote_path="Vorlesungsfolien",
    )

    assert remote is not None
    assert remote.ilias_object_id == "42"
    assert remote.remote_version == "3"
    assert remote.remote_path == "Vorlesungsfolien"


def test_rejects_unrelated_or_cross_host_links() -> None:
    assert parse_folder_link(
        text="Fremd",
        href="https://example.org/goto.php/fold/1",
        expected_hostname="ilias.uni-mannheim.de",
    ) is None


def test_top_level_folder_selection_skips_unselected_trees() -> None:
    selected = CourseConfig(
        name="Kurs",
        url="https://ilias.uni-mannheim.de/goto.php/crs/1",
        target_folder="Kurs",
        include_folders=("Vorlesung",),
    )
    all_folders = CourseConfig(
        name="Kurs",
        url=selected.url,
        target_folder="Kurs",
    )

    assert should_visit_top_level_folder(selected, "Vorlesung")
    assert not should_visit_top_level_folder(selected, "Übungen")
    assert should_visit_top_level_folder(all_folders, "Übungen")
    assert parse_file_link(
        text="Seite",
        href="https://ilias.uni-mannheim.de/ilias.php?cmd=show&ref_id=42",
        expected_hostname="ilias.uni-mannheim.de",
        course_name="Kurs",
        remote_path="",
    ) is None


def test_serial_crawl_reuses_loaded_course_page() -> None:
    root = "https://ilias.uni-mannheim.de/goto.php/crs/1"
    folder_one = "https://ilias.uni-mannheim.de/goto.php/fold/10"
    folder_two = "https://ilias.uni-mannheim.de/goto.php/fold/20"
    browser = _FakeBrowser(
        root,
        {
            root: [
                {"text": "Vorlesung", "href": folder_one},
                {"text": "Übungen", "href": folder_two},
            ],
            folder_one: [
                {
                    "text": "VL01.pdf",
                    "href": (
                        "https://ilias.uni-mannheim.de/ilias.php?cmd=sendfile"
                        "&cmdClass=ilObjFileGUI&ref_id=101&v=1"
                    ),
                }
            ],
            folder_two: [
                {
                    "text": "Blatt01.pdf",
                    "href": (
                        "https://ilias.uni-mannheim.de/ilias.php?cmd=sendfile"
                        "&cmdClass=ilObjFileGUI&ref_id=201&v=1"
                    ),
                }
            ],
        },
    )
    course = CourseConfig(name="Kurs", url=root, target_folder="Kurs")

    result = discover_files(browser, course, root_already_loaded=True)

    assert browser.navigations == [folder_one, folder_two]
    assert result.pages_visited == 3
    assert [item.remote_path for item in result.files] == ["Vorlesung", "Übungen"]


def test_exercise_assignments_are_crawled_in_mode_all() -> None:
    host = "https://ilias.uni-mannheim.de"
    root = f"{host}/goto.php/fold/1"
    exercise = f"{host}/goto.php/exc/77"
    base = f"{host}/ilias.php?baseClass=ilexercisehandlergui&ref_id=77"
    mode_all = f"{base}&cmdClass=ilObjExerciseGUI&cmd=showOverview&mode=all"
    assignment = f"{base}&cmdClass=ilAssignmentPresentationGUI&mode=all&ass_id=5"
    browser = _FakeBrowser(
        root,
        {
            root: [{"text": "Projektblätter", "href": exercise}],
            exercise: [
                {"text": "Laufende", "href": mode_all.replace("mode=all", "mode=ongoing")},
                {"text": "Alle", "href": mode_all},
            ],
            mode_all: [
                {"text": "P01", "href": assignment},
                {"text": "Arbeitsanweisung anzeigen", "href": assignment},
            ],
            assignment: [
                {
                    "text": "Download",
                    "href": (
                        f"{base}&cmdClass=ilexsubmissiongui&cmd=downloadFile"
                        "&ass_id=5&file=P1.pdf"
                    ),
                },
                {"text": "Download", "href": f"{base}&cmd=downloadFile&ass_id=5&file=x.pdf"},
            ],
        },
    )
    course = CourseConfig(name="Kurs", url=root, target_folder="Kurs")

    result = discover_files(browser, course, root_already_loaded=True)

    assert browser.navigations == [exercise, mode_all, assignment]
    assert result.top_level_folders == ("Projektblätter",)
    assert [(f.remote_path, f.filename, f.ilias_object_id) for f in result.files] == [
        ("Projektblätter/P01", "P1.pdf", "exc:77:5:P1.pdf")
    ]


def test_failing_exercise_does_not_break_folder_crawl() -> None:
    host = "https://ilias.uni-mannheim.de"
    root = f"{host}/goto.php/crs/1"
    folder = f"{host}/goto.php/fold/10"
    exercise = f"{host}/goto.php/exc/77"
    browser = _FakeBrowser(
        root,
        {
            root: [
                {"text": "Projektblätter", "href": exercise},
                {"text": "Vorlesung", "href": folder},
            ],
            folder: [
                {
                    "text": "VL01.pdf",
                    "href": f"{host}/ilias.php?cmd=sendfile&cmdClass=ilObjFileGUI&ref_id=101",
                }
            ],
            # No entry for the exercise URL -> the fake raises KeyError.
        },
    )
    course = CourseConfig(name="Kurs", url=root, target_folder="Kurs")

    result = discover_files(browser, course, root_already_loaded=True)

    assert [item.filename for item in result.files] == ["VL01.pdf"]
