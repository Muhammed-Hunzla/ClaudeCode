"""Spec §12 continuity acceptance criteria, end to end through the hook, in both clients.

Criteria covered elsewhere (not duplicated here):
- Stop blocks exactly once, then warns: test_continuity_hooks.py
  `test_record_check_blocks_once_before_the_extraction_gate` and
  `test_record_continuation_prompt_keeps_the_turn_snapshots`.
- Docs-only turns are not blocked: `test_docs_only_turn_passes_the_record_check`.
- Detached HEAD and no git (§13): Tasks 32 and 34 (`test_detached_head_note_is_keyed_by_sha`,
  `test_record_check_is_skipped_without_git`).
"""

import sys
import types
from datetime import UTC, datetime

import pytest

from project_context import continuity, hooks, knowledge, retrieval, verify_gate
from project_context.hooks import handle_hook

CLIENTS = ["claude-code", "codex"]


def event(engine, root, client, name, session="s", **extra):
    payload = {"hook_event_name": name, "session_id": session, "cwd": str(root)}
    payload.update(extra)
    return handle_hook(engine, client, payload)


def turn(engine, root, client, value, write_resume=None, session="s", **note):
    event(engine, root, client, "UserPromptSubmit", session, prompt=f"change {value}")
    (root / "src" / "a.py").write_text(f"x = {value}\n")
    if write_resume is not None:
        write_resume(root, **note)
    return event(engine, root, client, "Stop", session, last_assistant_message="done")


@pytest.fixture
def quiet(monkeypatch):
    """No extraction gate; P5 and P6 stand-ins that add nothing to the card; no profile file."""
    monkeypatch.setattr(hooks, "stop_gate", lambda *a, **k: {})
    monkeypatch.setattr(knowledge, "write_profile", lambda *a, **k: None)
    health = types.SimpleNamespace(is_stale=lambda hours=24: False, failures_for_card=list)
    monkeypatch.setitem(sys.modules, "project_context.health", health)
    for name, value in (
        ("reset_shown", lambda *a, **k: None),
        ("context_paused", lambda root: False),
        ("code_graph_pointer", lambda root: None),
    ):
        monkeypatch.setattr(retrieval, name, value, raising=False)


EXPECTED = {
    "startup": ["Uncommitted changes: 0", "Open questions: Q-marker"],
    "resume": ["Next step: N-marker", "Since your last turn:"],
    "clear": ["G-marker", "C-marker"],
    "compact": ["G-marker", "C-marker"],
    "fork": ["G-marker", "written by session s"],
}
ABSENT = {"resume": ["C-marker"], "startup": ["Since your last turn"]}


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("source", sorted(EXPECTED))
def test_card_is_short_and_source_specific(
    git_project, fake_spaces, quiet, write_resume, git, client, source
):
    engine, root, _ = git_project
    note = {
        "goal": "G-marker",
        "extra": {
            "Next step": "N-marker",
            "Exact commands": "C-marker",
            "Open questions": "Q-marker",
        },
    }
    turn(engine, root, client, 2, write_resume, **note)
    (root / "src" / "a.py").write_text("x = 1\n")  # back to the committed content
    # The hook's repository-hygiene guard appends default ignores to .gitignore; commit them so
    # the card's uncommitted-change count reflects only the source edit under test.
    git(root, "commit", "-qam", "hook ignores", "--allow-empty")
    session = "child" if source == "fork" else "s"
    out = event(engine, root, client, "SessionStart", session, source=source)
    card = out["hookSpecificOutput"]["additionalContext"]
    assert len(card) <= continuity.CARD_LIMIT
    assert card.startswith(f"SESSION CARD ({source}) · space personal · branch main")
    for text in EXPECTED[source]:
        assert text in card
    for text in ABSENT.get(source, []):
        assert text not in card


@pytest.mark.parametrize("source", sorted(EXPECTED))
def test_every_card_fits_through_the_hook(git_project, fake_spaces, quiet, write_resume, source):
    engine, root, _ = git_project
    long = {"Done": "d" * 5000, "Next step": "n" * 5000, "Open questions": "q" * 5000}
    turn(engine, root, "codex", 2, write_resume, goal="g" * 5000, extra=long)
    out = event(engine, root, "codex", "SessionStart", source=source)
    assert len(out["hookSpecificOutput"]["additionalContext"]) <= continuity.CARD_LIMIT


@pytest.mark.parametrize("client", CLIENTS)
def test_history_keeps_five_versions_through_the_hook(
    git_project, fake_spaces, quiet, write_resume, client
):
    engine, root, _ = git_project
    for value in range(7):
        out = turn(engine, root, client, value + 2, write_resume, goal=f"goal {value}")
        assert out.get("decision") != "block"
    folder = continuity.resume_path(root, "main").parent / ".history" / "main"
    versions = sorted(folder.glob("*.md"))
    assert len(versions) == 5
    assert "goal 6" in versions[-1].read_text()
    header, _ = continuity.split_note(continuity.resume_path(root, "main").read_text())
    assert header["client"] == client


@pytest.mark.parametrize("client", CLIENTS)
def test_daily_note_regenerates_every_turn(git_project, fake_spaces, quiet, write_resume, client):
    engine, root, _ = git_project
    space, spaces = fake_spaces
    event(engine, root, client, "SessionStart", source="startup")
    # A personal daily note is the repo's own (ADR 0015).
    daily = spaces.notes_space(space, root).daily_dir / f"{datetime.now(UTC).date().isoformat()}.md"
    turn(engine, root, client, 2, write_resume, extra={"Done": "- first piece"})
    assert daily.read_text().count(f"· {client} ·") == 1
    turn(engine, root, client, 3, write_resume, extra={"Done": "- second piece"})
    text = daily.read_text()
    assert text.count(f"· {client} ·") == 2 and "  - second piece" in text


@pytest.mark.parametrize("client", CLIENTS)
def test_changelog_line_is_part_of_the_single_record_block(git_project, fake_spaces, quiet, client):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "true", None, False)
    first = turn(engine, root, client, 2)
    assert first["decision"] == "block"
    assert first["reason"].startswith(continuity.RECORD_CONTINUATION)
    assert "resume note" in first["reason"] and "`- [Area] what changed`" in first["reason"]
    assert "Verified" in first["systemMessage"]
    with (root / "CHANGELOG.md").open("a") as handle:
        handle.write("- [Continuity] record check names the changelog line\n")
    continuity.resume_path(root, "main").write_text("## Goal\nfinish\n")
    if client == "codex":
        event(engine, root, client, "UserPromptSubmit", prompt=first["reason"])
    second = event(engine, root, client, "Stop", last_assistant_message="done")
    assert second.get("decision") != "block"
    assert "Record check" not in second.get("systemMessage", "")
