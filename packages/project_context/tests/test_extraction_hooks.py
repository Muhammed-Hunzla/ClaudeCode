import json

import pytest

from project_context.engine import Engine
from project_context.hooks import handle_hook
from project_context.models import STOP_CONTINUATIONS


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    e = Engine(tmp_path / "registry")
    return e, e.register(root)["project_id"]


def prompt(e, p, client="codex", text="Use SQLite for storage."):
    return handle_hook(
        e,
        client,
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "s",
            "project_ref": p,
            "prompt": text,
            "turn_id": "t",
        },
    )


def stop(e, p, client="codex", **extra):
    return handle_hook(
        e, client, dict(hook_event_name="Stop", session_id="s", project_ref=p, **extra)
    )


@pytest.mark.parametrize("prefix", STOP_CONTINUATIONS)
def test_replayed_continuations_never_become_claimable_user_text(project, prefix):
    e, p = project
    prompt(e, p)
    replay = prefix + "Replayed stop reason: finish the turn"
    # Captured by the prompt hook (the extraction prefix returns before capture) ...
    handle_hook(
        e,
        "codex",
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "s",
            "project_ref": p,
            "prompt": replay,
            "turn_id": "t2",
        },
    )
    # ... and as a transcript import would store it.
    e.record_event(
        p,
        {
            "source": "codex",
            "session_id": "s",
            "source_id": "transcript:replay",
            "role": "user",
            "body": replay,
            "metadata": {"capture_origin": "transcript"},
        },
    )
    batch = e.claim_extraction(p, "codex", "s")
    assert "Use SQLite for storage." in json.dumps(batch)
    assert "Replayed stop reason" not in json.dumps(batch)
    with e.connect(p) as db:
        bodies = [row[0] for row in db.execute("SELECT body FROM extraction_chunks")]
    assert bodies and not any("Replayed stop reason" in body for body in bodies)


@pytest.mark.parametrize("client", ["codex", "claude-code"])
def test_prompt_and_once_only_stop(project, client):
    e, p = project
    result = prompt(e, p, client)
    text = result["hookSpecificOutput"]["additionalContext"]
    assert "claim_extraction" in text
    assert len(text.encode()) <= 2000
    first = stop(e, p, client)
    assert first["decision"] == "block"
    # Codex treats the Stop reason as another prompt; it must not reset the gate.
    prompt(e, p, client, first["reason"])
    second = stop(e, p, client)
    assert "decision" not in second
    assert "pending" in second["systemMessage"]


@pytest.mark.parametrize("client", ["codex", "claude-code"])
def test_receipt_allows_stop_and_final_is_next_turn(project, client):
    e, p = project
    prompt(e, p, client)
    b = e.claim_extraction(p, client, "s")
    e.complete_extraction(
        p,
        client,
        "s",
        b["batch_id"],
        b["lease_token"],
        [],
        [],
        [],
        [c["chunk_id"] for c in b["chunks"]],
    )
    result = stop(e, p, client, last_assistant_message="Task finished.")
    assert "decision" not in result
    assert e.extraction_status(p)["pending_chunks"] > 0


def test_extraction_tool_output_not_captured(project):
    e, p = project
    handle_hook(
        e,
        "codex",
        {
            "hook_event_name": "PostToolUse",
            "session_id": "s",
            "project_ref": p,
            "tool_name": "mcp__project_context__claim_extraction",
            "tool_response": {"chunks": ["bookkeeping"]},
        },
    )
    with e.connect(p) as db:
        assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_extracted_relationship_is_projected(project):
    from project_context.routing import publish_context

    e, p = project
    e.record_event(
        p,
        {
            "source": "codex",
            "source_id": "fact",
            "session_id": "s",
            "role": "user",
            "body": "Ada owns the API.",
        },
    )
    b = e.claim_extraction(p, "codex", "s")
    refs = [{"chunk_id": b["chunks"][0]["chunk_id"], "quote": "Ada owns the API."}]
    r = e.complete_extraction(
        p,
        "codex",
        "s",
        b["batch_id"],
        b["lease_token"],
        [],
        [
            {"id": "ada", "kind": "person", "name": "Ada", "evidence": refs},
            {"id": "api", "kind": "component", "name": "API", "evidence": refs},
        ],
        [{"source_id": "ada", "target_id": "api", "kind": "owns", "evidence": refs}],
        [c["chunk_id"] for c in b["chunks"]],
    )
    publish_context(e, p)
    pages = list((e.project_root(p) / ".project-memory/context/wiki").glob("rev-*/entity-*.md"))
    owner = next(path.read_text() for path in pages if r["entity_ids"][0] in path.read_text())
    assert "owns" in owner and "[[wiki/" in owner
    assert b["chunks"][0]["event_id"] in owner


def test_extraction_instruction_separate_from_untrusted_evidence(project):
    e, p = project
    e.record_event(
        p,
        {"source": "test", "source_id": "db", "body": "We store project memory in SQLite storage"},
    )
    text = prompt(e, p, text="Should we keep SQLite for storage of memory?")["hookSpecificOutput"][
        "additionalContext"
    ]
    assert text.index("claim_extraction") < text.index("PROJECT CONTEXT LOOKUP")


@pytest.mark.parametrize("client", ["codex", "claude-code"])
def test_modular_checkpoint_is_delivered_before_historical_evidence(project, client):
    e, p = project
    e.record_event(
        p, {"source": "test", "source_id": "dash", "body": "dashboard page layout agreed"}
    )
    text = prompt(e, p, client, "Add a second dashboard page.")["hookSpecificOutput"][
        "additionalContext"
    ]
    assert "IMPLEMENTATION GATE:" in text
    assert text.index("IMPLEMENTATION GATE:") < text.index("PROJECT CONTEXT LOOKUP")
    assert "reusability.md" in text
    assert "Before editing" in text and "After the last edit" in text
    assert "all consumers" in text and "common pipeline" in text
    assert "claim_extraction" in text
    assert len(text.encode()) <= 2000
