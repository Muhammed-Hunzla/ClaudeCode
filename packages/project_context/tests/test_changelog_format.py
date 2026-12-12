import pytest

from project_context import changelog_format

GOOD = """# Changelog

Entries: one `- [Area] summary` line per change.

## [Unreleased]

### Added
- [installer] Codex `project_doc_max_bytes` owned entry.
-

### Changed
- [rules] Revert the wording change from 2026-12-01.
- [rules] Reverse proxy note is not a reversal and needs no date.

## [0.1.0] — 2026-08-07
- Released entries keep their original format
  including wrapped lines.
"""


def test_good_changelog_has_no_problems():
    assert changelog_format.problems(GOOD) == []


@pytest.mark.parametrize(
    "entry, fragment",
    [
        ("- Added a thing", "- [Area] summary"),
        ("* [installer] Star bullet", "- [Area] summary"),
        ("- [installer] Long entry\n  wrapped onto two lines", "one line"),
        ("- [rules] Revert the wording change", "date"),
        ("- [rules] Rolls back the cache", "date"),
    ],
)
def test_each_format_problem_is_reported_once(entry, fragment):
    found = changelog_format.problems("## [Unreleased]\n\n### Added\n" + entry + "\n")
    assert len(found) == 1 and fragment in found[0], found


def test_problems_name_line_numbers_and_only_cover_unreleased():
    text = "# Changelog\n\n## [Unreleased]\n- bad entry\n\n## [1.0.0]\n- also old style\n"
    assert changelog_format.problems(text) == ["line 4: start each change with '- [Area] summary'"]


def test_report_tolerates_a_missing_file(tmp_path):
    assert changelog_format.report(tmp_path / "CHANGELOG.md") == {
        "path": str(tmp_path / "CHANGELOG.md"),
        "problems": [],
    }


def test_unreleased_entries_lists_bullets_of_the_unreleased_section_only():
    text = (
        "# Changelog\n\n## [Unreleased]\n\n### Added\n- [A] one\n* [B] two\n- \nplain\n"
        "## [1.0.0]\n- [C] old\n"
    )
    assert changelog_format.unreleased_entries(text) == ["- [A] one", "* [B] two"]
