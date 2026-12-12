"""Spec §12 Context acceptance criteria, exercised through the real hook path."""

import json
import os
from pathlib import Path

import pytest

from project_context import retrieval, spaces
from project_context.engine import Engine
from project_context.hooks import handle_hook
from project_context.models import LOOKUP_START

CLIENTS = ["codex", "claude-code"]
RULES = [
    "violet on desktop",
    "teal on mobile",
    "contrast must pass AA",
    "tokens live in theme.css",
    "changes need design review",
    "dark mode uses slate",
    "hover state darkens ten percent",
    "focus ring uses amber",
    "print styles drop it entirely",
    "email templates copy it",
    "marketing site follows it",
    "docs site keeps legacy blue",
]
QUESTION = "What did we decide about the header colour rules?"


def seed(engine, root):
    project = engine.register(root)["project_id"]
    event = engine.record_event(
        project,
        {
            "source": "test",
            "source_id": "rules",
            "session_id": "old",
            "role": "user",
            "body": "Header colour rules were agreed in review",
        },
    )["event_id"]
    for rule in RULES:
        engine.record_record(project, "decision", f"Header colour: {rule}", [event], "confirmed")
    return project


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("PROJECT_CONTEXT_OFF", raising=False)
    root = tmp_path / "project"
    root.mkdir()
    engine = Engine(tmp_path / "registry")
    return engine, seed(engine, root), root


def hook(engine, root, event, client="codex", session="s", **extra):
    payload = {"hook_event_name": event, "session_id": session, "cwd": str(root), **extra}
    return handle_hook(engine, client, payload)


def ask(engine, root, prompt, client="codex", session="s", turn="t"):
    out = hook(engine, root, "UserPromptSubmit", client, session, turn_id=turn, prompt=prompt)
    return out["hookSpecificOutput"]["additionalContext"]


def pointer_lines(text):
    if LOOKUP_START not in text:
        return []
    return [line for line in text.split(LOOKUP_START, 1)[1].splitlines() if line.startswith("- ")]


@pytest.mark.parametrize("client", CLIENTS)
def test_at_most_five_pointer_lines(world, client):
    engine, _, root = world
    lines = pointer_lines(ask(engine, root, QUESTION, client))
    assert len(lines) == 5
    assert all(len(line[2:].split(" · ")) >= 4 for line in lines)


@pytest.mark.parametrize("client", CLIENTS)
def test_items_are_not_repeated_in_a_session(world, client):
    engine, _, root = world
    first = pointer_lines(ask(engine, root, QUESTION, client, turn="1"))
    second = pointer_lines(ask(engine, root, QUESTION, client, turn="2"))
    assert first and second and not set(first) & set(second)


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("source", ["clear", "compact"])
def test_shown_set_resets_after_clear_and_compact(world, client, source):
    engine, _, root = world
    first = pointer_lines(ask(engine, root, QUESTION, client, turn="1"))
    hook(engine, root, "SessionStart", client, source=source)
    assert pointer_lines(ask(engine, root, QUESTION, client, turn="2")) == first


def test_post_compact_event_resets_too(world):
    engine, _, root = world
    first = pointer_lines(ask(engine, root, QUESTION, turn="1"))
    hook(engine, root, "PostCompact")
    assert pointer_lines(ask(engine, root, QUESTION, turn="2")) == first


def test_resume_keeps_the_shown_set(world):
    engine, _, root = world
    first = pointer_lines(ask(engine, root, QUESTION, turn="1"))
    hook(engine, root, "SessionStart", source="resume")
    assert not set(first) & set(pointer_lines(ask(engine, root, QUESTION, turn="2")))


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize(
    "prompt",
    [
        "ok",
        "/foo",
        "header colour rules?",
        '<pasted_content id="1">' + "header colour " * 50 + "</pasted_content> rules?",
    ],
)
def test_trivial_prompts_inject_nothing(world, client, prompt):
    engine, _, root = world
    text = ask(engine, root, prompt, client)
    assert pointer_lines(text) == [] and "fetch:" not in text


def test_doc_headings_and_code_graph_nodes_are_pointers(world):
    engine, _, root = world
    (root / "docs").mkdir()
    (root / "docs/ROADMAP.md").write_text(
        "# Roadmap\n\n## Header colour picker\n\nShip the header colour picker.\n"
    )
    (root / ".ua").mkdir()
    (root / ".ua/knowledge-graph.json").write_text(
        json.dumps(
            {
                "kind": "codebase",
                "project": {"gitCommitHash": "a" * 40},
                "nodes": [
                    {
                        "id": "fn",
                        "type": "function",
                        "name": "paint_header_colour",
                        "filePath": "src/ui/header.py",
                        "lineRange": [10, 42],
                        "summary": "Applies the header colour rules",
                        "tags": [],
                        "complexity": "simple",
                    }
                ],
                "edges": [],
                "layers": [{"id": "ui", "name": "UI", "description": "", "nodeIds": ["fn"]}],
            }
        )
    )
    lines = pointer_lines(ask(engine, root, QUESTION))
    doc = (
        "- doc · Roadmap › Header colour picker · doc · docs/ROADMAP.md#Header colour picker L3-L5"
    )
    assert doc in lines
    assert (
        "- function · paint_header_colour · graph · src/ui/header.py › paint_header_colour"
        " · UI · L10-L42" in lines
    )


@pytest.mark.parametrize("switch", ["project", "global", "env"])
def test_switches_pause_injection(world, monkeypatch, switch):
    engine, _, root = world
    if switch == "project":
        (root / ".project-memory").mkdir(exist_ok=True)
        (root / ".project-memory/context-off").write_text("")
    elif switch == "global":
        path = Path(os.environ["HOME"]) / ".project-context/context-off"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    else:
        monkeypatch.setenv("PROJECT_CONTEXT_OFF", "1")
    assert retrieval.context_paused(root)
    assert pointer_lines(ask(engine, root, QUESTION)) == []


def test_other_space_records_are_never_injected(work_spaces, tmp_path):
    engine = Engine(tmp_path / "registry")
    roots = {"acme": work_spaces.acme / "repo", "mine": work_spaces.personal / "repo"}
    for root in roots.values():
        seed(engine, root)
    # The pin, not the working directory, decides: each session is pinned to one space and
    # then asked from a project of the other space.
    spaces.pin_space(None, None, "codex", "company", str(roots["acme"]))
    spaces.pin_space(None, None, "codex", "private", str(roots["mine"]))
    assert pointer_lines(ask(engine, roots["mine"], QUESTION, session="company")) == []
    assert pointer_lines(ask(engine, roots["acme"], QUESTION, session="private")) == []
    assert len(pointer_lines(ask(engine, roots["acme"], QUESTION, session="company"))) == 5
    assert len(pointer_lines(ask(engine, roots["mine"], QUESTION, session="private"))) == 5


@pytest.mark.parametrize("client", CLIENTS)
def test_injected_block_is_at_most_about_300_tokens(world, client):
    engine, project, root = world
    for index in range(10):
        event = engine.record_event(
            project,
            {
                "source": "test",
                "source_id": f"long{index}",
                "session_id": "old",
                "body": f"Header colour rules long note {index} " + "é" * 400,
            },
        )["event_id"]
        engine.record_record(
            project,
            "requirement",
            f"Header colour rules requirement {index} " + "w" * 300,
            [event],
            "confirmed",
        )
    text = ask(engine, root, QUESTION, client)
    block = text[text.index(LOOKUP_START) :].split("notices: ", 1)[0]
    assert len(pointer_lines(text)) == 5
    assert len(block.encode()) <= retrieval.POINTER_BLOCK_BYTES
    assert len(block.encode()) / 4 <= 300


@pytest.mark.parametrize("client", CLIENTS)
def test_read_only_store_still_injects_degraded_pointers(
    world, read_only_store_during_lookup, client
):
    engine, project, root = world
    text = ask(engine, root, QUESTION, client)
    assert read_only_store_during_lookup["read_only"] == 1
    # The read-only fallback ranks raw events only (no records), so one pointer here.
    assert "status=degraded" in text and len(pointer_lines(text)) == 1
    # Fallback pointers are never marked shown: the write path is what failed.
    assert retrieval.shown_locators(engine, project, client, "s") == set()


def test_a_prompt_defers_a_large_graph_but_session_start_indexes_it(world, monkeypatch):
    engine, _, root = world
    (root / ".ua").mkdir()
    (root / ".ua/knowledge-graph.json").write_text(
        json.dumps({"kind": "codebase", "nodes": [], "edges": [], "layers": [], "pad": "x" * 64})
    )
    monkeypatch.setattr(retrieval, "PROMPT_GRAPH_BYTES", 16)
    text = ask(engine, root, QUESTION)
    assert "code graph index deferred" in text
    caps = []
    real = retrieval.refresh_indexes
    monkeypatch.setattr(
        retrieval,
        "refresh_indexes",
        lambda eng, pid, cap=None: caps.append(cap) or real(eng, pid, cap),
    )
    hook(engine, root, "SessionStart", session="fresh", source="startup")
    assert caps == [None]
