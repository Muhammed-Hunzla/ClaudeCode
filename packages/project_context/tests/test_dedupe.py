import pytest

from project_context import dedupe, models, secret_guard

BASE = (
    "The deployment pipeline runs the integration tests against the staging database "
    "every night before the release branch is cut"
)


def test_normalise_collapses_case_space_and_edge_punctuation():
    assert dedupe.normalise("  Use   SQLite!!\n") == "use sqlite"
    assert dedupe.normalise("Use SQLite.") == dedupe.normalise("use  sqlite")


def test_content_key_depends_on_kind_subject_and_normalised_text():
    key = dedupe.content_key("decision", "Use SQLite.")
    assert key == dedupe.content_key("decision", "  use sqlite ")
    assert key != dedupe.content_key("requirement", "Use SQLite.")
    assert key != dedupe.content_key("decision", "Use SQLite.", "db:engine")
    assert len(key) == 64


def test_similarity_threshold_examples():
    assert dedupe.similarity(BASE, BASE + " today") >= dedupe.FUZZY_THRESHOLD
    assert (
        dedupe.similarity(
            "Invoice totals are rounded to two decimals",
            "Invoice totals are rounded to three decimals",
        )
        < dedupe.FUZZY_THRESHOLD
    )
    assert dedupe.similarity("", BASE) == 0.0


def test_short_and_low_entropy_text_skips_fuzzy_step():
    assert not dedupe.fuzzy_eligible("ok.")
    assert not dedupe.fuzzy_eligible("aaaaaaaaaaaa")
    assert dedupe.fuzzy_eligible(BASE)


def test_entropy_is_public_and_shared_with_secret_scan():
    assert secret_guard.entropy("aaaa") == 0.0
    assert secret_guard.entropy("ab") == 1.0


def test_normalise_folds_unicode_forms_and_case():
    assert dedupe.normalise("café") == dedupe.normalise("café")
    assert dedupe.normalise("Ｕse ＳQLite") == "use sqlite"
    assert dedupe.normalise("Straße") == dedupe.normalise("STRASSE")
    assert dedupe.content_key("fact", "café") == dedupe.content_key("fact", "café")


def test_content_key_is_total_for_lone_surrogates():
    key = dedupe.content_key("fact", "bad \ud800 text")
    assert len(key) == 64
    assert key != dedupe.content_key("fact", "bad  text")


def test_empty_and_punctuation_only_text():
    for text in ("", "   ", "...!!"):
        assert dedupe.normalise(text) == ""
        assert len(dedupe.content_key("fact", text)) == 64
        assert not dedupe.fuzzy_eligible(text)
    assert dedupe.content_key("fact", "") == dedupe.content_key("fact", "...")


def test_identical_text_similarity_is_one():
    assert dedupe.similarity(BASE, BASE) == 1.0


def test_fuzzy_char_boundary_is_six():
    assert not dedupe.fuzzy_eligible("abcde")
    assert dedupe.fuzzy_eligible("abcdef")


def test_better_level_equal_and_unknown_incoming():
    assert models.better_level("observed", "observed") == "observed"
    assert models.better_level("proposed", "disputed") == "proposed"
    assert models.better_level("confirmed", "bogus") == "confirmed"


def test_better_level_never_downgrades_and_keeps_disputed():
    assert models.better_level("proposed", "confirmed") == "confirmed"
    assert models.better_level("confirmed", "proposed") == "confirmed"
    assert models.better_level("proposed", "observed") == "observed"
    assert models.better_level("disputed", "confirmed") == "disputed"
    assert models.LEVEL_RANK["confirmed"] < models.LEVEL_RANK["observed"]
    assert models.LEVEL_RANK["observed"] < models.LEVEL_RANK["proposed"]


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Agents must run the full suite", "Agents must not run the full suite"),
        ("We use the cache", "We never use the cache"),
        ("Do it with retries", "Do it without retries"),
        ("The job can start", "The job cannot start"),
        ("It does work", "It doesn't work"),
        ("It does work", "It doesn’t work"),
        ("It does work", "It doesnt work"),
        ("No caching here", "Caching here"),
        ("The input is valid", "The input is invalid"),
        ("The step is safe", "The step is unsafe"),
        ("The flag is enabled", "The flag is disabled"),
    ],
)
def test_polarity_differences_are_detected(a, b):
    assert not dedupe.same_polarity(a, b)
    assert not dedupe.same_polarity(b, a)


def test_same_polarity_allows_ordinary_rewording():
    assert dedupe.same_polarity(BASE, BASE + " today")
    assert dedupe.same_polarity("Do not deploy on Friday", "do NOT deploy on friday!")
    assert dedupe.same_polarity("Install the tool", "Install the tool now")


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (
            "The nightly job fails to upload the report",
            "The nightly job manages to upload the report",
        ),
        ("Agents avoid the shared cache", "Agents use the shared cache"),
        ("The server refuses old tokens", "The server accepts old tokens"),
        ("The build includes the docs folder", "The build excludes the docs folder"),
        ("Run every test except the slow ones", "Run every test and the slow ones"),
        ("Always retry the upload", "Rarely retry the upload"),
        ("Agents must update the changelog", "Agents may update the changelog"),
        ("CI skips the lint step", "CI runs the lint step"),
        ("The v1 endpoint is deprecated", "The v1 endpoint is supported"),
        ("Keep ten backups", "Keep two backups"),
        ("Deploy the first region", "Deploy the second region"),
        ("Keep at least five backups", "Keep at most five backups"),
        ("Deploy before the freeze", "Deploy after the freeze"),
        ("Use the cache unless offline", "Use the cache when offline"),
    ],
)
def test_meaning_marker_differences_keep_facts_apart(a, b):
    assert not dedupe.same_meaning_markers(a, b)
    assert not dedupe.same_meaning_markers(b, a)
    assert dedupe.same_polarity is dedupe.same_meaning_markers


def test_meaning_markers_allow_ordinary_rewording():
    assert dedupe.same_meaning_markers(BASE, BASE + " today")
    reordered = (
        "Every night the deployment pipeline runs the integration tests against the staging "
        "database before the release branch is cut"
    )
    assert dedupe.same_meaning_markers(BASE, reordered)
    assert dedupe.same_meaning_markers(
        "Agents must update the changelog", "agents MUST update the changelog!"
    )
    assert dedupe.similarity(BASE, BASE + " today") >= dedupe.FUZZY_THRESHOLD


def test_numbers_must_match():
    assert not dedupe.same_numbers("timeout 30s", "timeout 300s")
    assert not dedupe.same_numbers("retry 3 times", "retry times")
    assert not dedupe.same_numbers("port 80 then 443", "port 80 then 80")
    assert dedupe.same_numbers("port 80 then 443", "Port 80, then 443.")
    assert dedupe.same_numbers("no numbers", "none here either")
