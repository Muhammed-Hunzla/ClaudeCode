import json
from pathlib import Path

import pytest


def make_engine(tmp_path):
    from project_context.engine import Engine

    root = tmp_path / "project"
    root.mkdir()
    engine = Engine(tmp_path / "registry")
    project = engine.register(root)["project_id"]
    return engine, project, root


def add(engine, project, id="m1", text="Shared header navigation approved"):
    return engine.record_event(
        project,
        {"source": "test", "source_id": id, "session_id": "s1", "role": "user", "body": text},
    )


def test_router_and_separate_graph(tmp_path):
    from project_context.context_graph import refresh_context_graph
    from project_context.routing import publish_context, select_routes

    engine, project, root = make_engine(tmp_path)
    add(engine, project)
    publish_context(engine, project)
    assert (root / ".project-memory/context/index.md").exists()
    assert select_routes(engine, project, "header")["topic_ids"]
    code = root / ".ua/knowledge-graph.json"
    code.parent.mkdir()
    code.write_text("original code graph")
    graph = refresh_context_graph(engine, project)
    assert graph["validated"]
    assert code.read_text() == "original code graph"
    assert json.loads(Path(graph["output_path"]).read_text())["kind"] == "knowledge"


def test_history_import_idempotent_and_skips_reasoning(tmp_path):
    from project_context.imports import import_transcript

    engine, project, _root = make_engine(tmp_path)
    source = tmp_path / "history.jsonl"
    source.write_text(
        "\n".join(
            json.dumps(x)
            for x in [
                {
                    "type": "user",
                    "uuid": "u1",
                    "message": {"role": "user", "content": "Shared header"},
                },
                {
                    "type": "assistant",
                    "uuid": "a1",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "thinking", "thinking": "PRIVATE"},
                            {"type": "text", "text": "Header implemented"},
                        ],
                    },
                },
            ]
        )
    )
    assert import_transcript(engine, project, source, "claude-code")["inserted"] == 2
    assert import_transcript(engine, project, source, "claude-code")["inserted"] == 0
    rows = engine.connect(project).execute("select body from events").fetchall()
    assert "PRIVATE" not in str([tuple(r) for r in rows])


def test_export_deleted_source_retained(tmp_path):
    from project_context.imports import import_export

    engine, project, _root = make_engine(tmp_path)
    path = tmp_path / "messages.json"
    path.write_text(
        json.dumps([{"id": "m1", "text": "Requirement approved", "status": "deleted_remotely"}])
    )
    import_export(engine, project, path, "selected-channel")
    rows = engine.connect(project).execute("select body,source_status from events").fetchall()
    assert any(
        r["body"] == "Requirement approved" and r["source_status"] == "deleted_remotely"
        for r in rows
    )


def test_backup_restore(tmp_path):
    from project_context.operations import backup, restore

    engine, project, _root = make_engine(tmp_path)
    add(engine, project)
    result = backup(engine, project)
    target = tmp_path / "restored"
    restore(Path(result["path"]), target)
    import sqlite3

    with sqlite3.connect(target / "memory.sqlite") as conn:
        assert conn.execute("select count(*) from events").fetchone()[0] == 1
    with pytest.raises(FileExistsError):
        restore(Path(result["path"]), target)


def test_unknown_project_hook_requests_project(tmp_path):
    from project_context.engine import Engine
    from project_context.hooks import handle_hook

    result = handle_hook(
        Engine(tmp_path / "registry"),
        "codex",
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "s",
            "prompt": "continue",
            "cwd": str(tmp_path),
        },
    )
    assert "project" in result["hookSpecificOutput"]["additionalContext"].lower()


def test_prompt_hook_returns_fresh_evidence(tmp_path):
    from project_context.hooks import handle_hook

    engine, project, root = make_engine(tmp_path)
    add(engine, project, text="The header color is violet")
    engine.bind_session("codex", "s", project)
    result = handle_hook(
        engine,
        "codex",
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "s",
            "turn_id": "t1",
            "prompt": "What is the header color right now?",
            "cwd": str(root),
        },
    )
    assert "violet" in result["hookSpecificOutput"]["additionalContext"]
    add(engine, project, "m2", "Header color changed to teal")
    result = handle_hook(
        engine,
        "codex",
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "s",
            "turn_id": "t2",
            "prompt": "What is the header color right now?",
            "cwd": str(root),
        },
    )
    assert "teal" in result["hookSpecificOutput"]["additionalContext"]


def test_backup_checksum_detects_content_change(tmp_path):
    from project_context.operations import backup, restore

    engine, project, root = make_engine(tmp_path)
    content = root / ".project-memory/context"
    content.mkdir()
    (content / "note.md").write_text("approved")
    snapshot = Path(backup(engine, project)["path"])
    (snapshot / "context/note.md").write_text("tampered")
    with pytest.raises(ValueError, match="checksum"):
        restore(snapshot, tmp_path / "restore")


def test_restored_project_can_be_backed_up_again(tmp_path):
    from project_context.engine import Engine
    from project_context.operations import backup, restore

    engine, project, _root = make_engine(tmp_path)
    add(engine, project)
    first = Path(backup(engine, project)["path"])
    other = tmp_path / "other"
    other.mkdir()
    restore(first, other / ".project-memory")
    second_engine = Engine(tmp_path / "second-registry")
    second_engine.register(other)
    second = Path(backup(second_engine, project)["path"])
    assert restore(second, tmp_path / "last")["path"]


def test_router_survives_a_topic_page_removed_by_a_concurrent_publish(tmp_path):
    from project_context.routing import publish_context, select_routes

    engine, project, root = make_engine(tmp_path)
    add(engine, project)
    publish_context(engine, project)
    for page in (root / ".project-memory/context/wiki").rglob("*.md"):
        page.unlink()
    routes = select_routes(engine, project, "header")
    assert routes["event_ids"] == []
    assert routes["fallback"] is True
