import json
import sqlite3
from pathlib import Path

import pytest

from project_context.engine import Engine


def setup(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    engine = Engine(tmp_path / "registry")
    return engine, engine.register(root)["project_id"], root


def test_codex_dual_formats_preserve_repeated_messages_without_duplicates(tmp_path):
    from project_context.imports import import_transcript

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "selected.jsonl"
    rows = [{"type": "session_meta", "payload": {"id": "session"}}]
    for _ in range(2):
        rows += [
            {"type": "event_msg", "payload": {"type": "user_message", "message": "hello"}},
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "hello"}],
                },
            },
        ]
    rows += [
        {"type": "response_item", "payload": {"type": "reasoning", "summary": "PRIVATE"}},
        {"type": "event_msg", "payload": {"type": "agent_reasoning", "text": "PRIVATE"}},
        {"type": "event_msg", "payload": {"type": "agent_message", "message": "done"}},
    ]
    path.write_text("\n".join(map(json.dumps, rows)))
    assert import_transcript(engine, project, path, "codex")["inserted"] == 3
    assert import_transcript(engine, project, path, "codex")["inserted"] == 0
    with engine.connect(project) as db:
        bodies = [r[0] for r in db.execute("select body from events")]
    assert bodies.count("hello") == 2
    assert bodies.count("done") == 1
    assert "PRIVATE" not in str(bodies)


def test_claude_blocks_and_export_status(tmp_path):
    from project_context.imports import import_export, import_transcript

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "selected.jsonl"
    path.write_text(
        json.dumps(
            {
                "type": "assistant",
                "uuid": "a",
                "sessionId": "s",
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "thinking": "PRIVATE"},
                        {"type": "text", "text": "public"},
                        {"type": "tool_use", "input": {"text": "PRIVATE"}},
                    ],
                },
            }
        )
    )
    assert import_transcript(engine, project, path, "claude-code")["inserted"] == 1
    export = tmp_path / "export.json"
    export.write_text(json.dumps([{"id": "m", "text": "retained", "status": "deleted_remotely"}]))
    assert import_export(engine, project, export, "selected-channel")["inserted"] == 1
    assert import_export(engine, project, export, "selected-channel")["inserted"] == 0
    with engine.connect(project) as db:
        rows = db.execute("select body,source_status,metadata from events").fetchall()
    assert "PRIVATE" not in str([tuple(r) for r in rows])
    assert any(r["body"] == "retained" and r["source_status"] == "deleted_remotely" for r in rows)
    with pytest.raises(ValueError):
        import_transcript(engine, project, path, "unknown-client")


def test_backup_snapshot_and_restore_metadata_and_refuse_overwrite(tmp_path):
    from project_context.operations import backup, restore

    engine, project, root = setup(tmp_path)
    memory = root / ".project-memory"
    (memory / "context").mkdir()
    (memory / "context/index.md").write_text("router")
    engine.record_event(project, {"source": "test", "source_id": "a", "body": "before"})
    snapshot = Path(backup(engine, project)["path"])
    engine.record_event(project, {"source": "test", "source_id": "b", "body": "after"})
    target = tmp_path / "restored"
    restore(snapshot, target)
    with sqlite3.connect(target / "memory.sqlite") as db:
        assert db.execute("pragma integrity_check").fetchone()[0] == "ok"
        assert db.execute("select body from events").fetchall() == [("before",)]
    assert (target / "context/index.md").read_text() == "router"
    assert json.loads((target / "project.json").read_text())["project_id"] == project
    with pytest.raises(FileExistsError):
        restore(snapshot, target)


def test_backup_and_restore_never_copy_the_migration_failure_marker(tmp_path):
    from project_context import storage
    from project_context.operations import backup, restore

    engine, project, root = setup(tmp_path)
    memory = root / ".project-memory"
    marker = memory / storage.MIGRATION_MARKER
    marker.write_text('{"cause": "x", "at": "2000-01-01T00:00:00+00:00"}')
    snapshot = Path(backup(engine, project)["path"])
    assert not (snapshot / storage.MIGRATION_MARKER).exists()
    (snapshot / storage.MIGRATION_MARKER).write_text("{}")  # e.g. an older snapshot had one
    target = tmp_path / "restored"
    restore(snapshot, target)
    assert not (target / storage.MIGRATION_MARKER).exists()


def test_backup_rejects_symlinks_and_restore_invalid_database(tmp_path):
    from project_context.operations import backup, restore

    engine, project, root = setup(tmp_path)
    outside = tmp_path / "private"
    outside.write_text("private")
    link = root / ".project-memory/leak"
    link.symlink_to(outside)
    with pytest.raises(ValueError):
        backup(engine, project)
    invalid = tmp_path / "bad"
    invalid.mkdir()
    (invalid / "memory.sqlite").write_text("not sqlite")
    target = tmp_path / "restore"
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        restore(invalid, target)
    assert not target.exists()


def test_codex_appended_response_mirror_does_not_duplicate_prior_event(tmp_path):
    from project_context.imports import import_transcript

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "session.jsonl"
    event = {"type": "event_msg", "payload": {"type": "user_message", "message": "hello"}}
    path.write_text(json.dumps(event))
    assert import_transcript(engine, project, path, "codex")["inserted"] == 1
    response = {
        "type": "response_item",
        "payload": {
            "type": "message",
            "role": "user",
            "content": [{"type": "input_text", "text": "hello"}],
        },
    }
    path.write_text(json.dumps(event) + "\n" + json.dumps(response))
    assert import_transcript(engine, project, path, "codex")["inserted"] == 0


def test_export_retains_source_deletion_revision(tmp_path):
    from project_context.imports import import_export

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "messages.json"
    path.write_text(json.dumps([{"id": "m", "text": "retained"}]))
    import_export(engine, project, path, "selected")
    path.write_text(json.dumps([{"id": "m", "text": "retained", "status": "deleted_remotely"}]))
    assert import_export(engine, project, path, "selected")["inserted"] == 1
    with engine.connect(project) as db:
        assert (
            db.execute("select source_status from events order by revision").fetchall()[-1][0]
            == "deleted_remotely"
        )


def test_restore_refuses_target_inside_snapshot(tmp_path):
    from project_context.operations import backup, restore

    engine, project, _ = setup(tmp_path)
    snapshot = Path(backup(engine, project)["path"])
    with pytest.raises(ValueError, match="inside"):
        restore(snapshot, snapshot / "nested")
    assert not (snapshot / "nested").exists()


def test_history_discovery_isolates_projects_and_imports_matching_only(tmp_path, monkeypatch):
    from project_context.imports import discover_history, import_history

    engine, project, root = setup(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    claude = home / ".claude/projects" / str(root).replace("/", "-")
    claude.mkdir(parents=True)
    (claude / "s.jsonl").write_text(
        json.dumps({"type": "user", "uuid": "u", "message": {"role": "user", "content": "ours"}})
    )
    # A stale/wrong directory name cannot override explicit mismatching cwd.
    (claude / "wrong.jsonl").write_text(
        json.dumps(
            {"type": "user", "cwd": str(other), "message": {"role": "user", "content": "theirs"}}
        )
    )
    codex = home / ".codex/sessions/2026/10/29"
    codex.mkdir(parents=True)
    for name, cwd, text in [("ours", root, "codex ours"), ("theirs", other, "PRIVATE OTHER")]:
        (codex / f"{name}.jsonl").write_text(
            "\n".join(
                map(
                    json.dumps,
                    [
                        {"type": "session_meta", "payload": {"id": name, "cwd": str(cwd)}},
                        {"type": "event_msg", "payload": {"type": "user_message", "message": text}},
                    ],
                )
            )
        )
    manifest = discover_history(engine, project)
    assert len(manifest) == 2
    assert {entry["client"] for entry in manifest} == {"codex", "claude-code"}
    summary = import_history(engine, project)
    assert summary["inserted"] == 2
    assert summary["failed"] == 0
    assert import_history(engine, project)["inserted"] == 0
    with engine.connect(project) as db:
        assert "PRIVATE OTHER" not in str([tuple(r) for r in db.execute("select body from events")])


def test_history_discovery_ignores_symlinks_and_unidentified_codex(tmp_path, monkeypatch):
    from project_context.imports import discover_history

    engine, project, root = setup(tmp_path)
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    sessions = home / ".codex/sessions"
    sessions.mkdir(parents=True)
    outside = tmp_path / "outside.jsonl"
    outside.write_text(json.dumps({"type": "session_meta", "payload": {"cwd": str(root)}}))
    (sessions / "linked.jsonl").symlink_to(outside)
    (sessions / "unknown.jsonl").write_text(
        json.dumps(
            {"type": "event_msg", "payload": {"type": "user_message", "message": "unidentified"}}
        )
    )
    assert discover_history(engine, project) == []


def test_incremental_transcript_retries_partial_tail(tmp_path):
    from project_context.imports import import_transcript

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "s.jsonl"
    row = {"type": "user", "uuid": "u", "message": {"role": "user", "content": "first"}}
    initial = json.dumps(row) + "\n"
    path.write_text(initial + '{"type":')
    first = import_transcript(engine, project, path, "claude-code")
    assert first["partial"] and first["inserted"] == 1
    with path.open("a") as handle:
        handle.write('"assistant","uuid":"a","message":{"role":"assistant","content":"done"}}\n')
    second = import_transcript(engine, project, path, "claude-code")
    assert second["inserted"] == 1 and not second["partial"]
    assert second["bytes_read"] < path.stat().st_size
    assert import_transcript(engine, project, path, "claude-code")["unchanged"]


def test_hook_capture_failure_preserves_lookup_and_reports_warning(tmp_path):
    from project_context.hooks import handle_hook

    engine, project, root = setup(tmp_path)
    engine.record_event(project, {"source": "test", "source_id": "one", "body": "header violet"})
    transcript = tmp_path / "broken.jsonl"
    transcript.write_text("broken json\n")
    result = handle_hook(
        engine,
        "claude-code",
        {
            "session_id": "s",
            "cwd": str(root),
            "hook_event_name": "UserPromptSubmit",
            "prompt": "Remind me about the header violet choice",
            "transcript_path": str(transcript),
        },
    )
    text = result["hookSpecificOutput"]["additionalContext"]
    assert "violet" in text and "capture" in text.lower()
    assert len(text.encode()) <= 2000


def test_hook_rejects_transcript_from_other_project(tmp_path):
    from project_context.hooks import handle_hook

    engine, project, root = setup(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    transcript = tmp_path / "other.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "user",
                "uuid": "u",
                "cwd": str(other),
                "message": {"role": "user", "content": "PRIVATE OTHER"},
            }
        )
    )
    output = handle_hook(
        engine,
        "claude-code",
        {
            "session_id": "s",
            "cwd": str(root),
            "prompt": "hello",
            "transcript_path": str(transcript),
        },
    )
    assert "capture" in output["hookSpecificOutput"]["additionalContext"].lower()
    with engine.connect(project) as db:
        assert "PRIVATE OTHER" not in str([tuple(r) for r in db.execute("select body from events")])


def test_hook_auto_enrolls_confident_workspace_and_captures_stop(tmp_path, monkeypatch):
    from project_context import hooks
    from project_context.hooks import handle_hook

    engine = Engine(tmp_path / "registry")
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setattr(hooks, "_unsafe_workspace", lambda path: False)
    output = handle_hook(
        engine,
        "codex",
        {
            "session_id": "s",
            "cwd": str(root),
            "prompt": "header",
            "hook_event_name": "UserPromptSubmit",
        },
    )
    assert "IMPLEMENTATION GATE:" in output["hookSpecificOutput"]["additionalContext"]
    project = engine.projects()[0]["project_id"]
    handle_hook(
        engine,
        "codex",
        {
            "session_id": "s",
            "cwd": str(root),
            "turn_id": "t",
            "hook_event_name": "Stop",
            "last_assistant_message": "finished header",
        },
    )
    with engine.connect(project) as db:
        assert any(r[0] == "finished header" for r in db.execute("select body from events"))


def test_discovery_parent_project_does_not_absorb_nested_project(tmp_path, monkeypatch):
    from project_context.imports import discover_history

    engine, project, root = setup(tmp_path)
    nested = root / "nested"
    nested.mkdir()
    nested_id = engine.register(nested)["project_id"]
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    sessions = home / ".codex/sessions"
    sessions.mkdir(parents=True)
    (sessions / "nested.jsonl").write_text(
        json.dumps({"type": "session_meta", "payload": {"cwd": str(nested), "id": "nested"}})
    )
    assert discover_history(engine, project) == []
    assert len(discover_history(engine, nested_id)) == 1


def test_claude_hook_configures_only_verified_enrolled_project(tmp_path):
    from project_context.hooks import handle_hook

    engine, _, root = setup(tmp_path)
    handle_hook(engine, "claude-code", {"session_id": "s", "cwd": str(root), "prompt": "hello"})
    path = root / ".claude/settings.local.json"
    assert json.loads(path.read_text())["enabledPlugins"]["claude-mem@thedotmack"] is False
    assert not (tmp_path / ".claude/settings.local.json").exists()


def test_hook_binding_followup_without_cwd_and_prompt_path_override(tmp_path):
    from project_context.hooks import handle_hook

    engine, project, root = setup(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    other_id = engine.register(other)["project_id"]
    engine.record_event(other_id, {"source": "test", "source_id": "x", "body": "violet navigation"})
    handle_hook(engine, "codex", {"session_id": "s", "cwd": str(root), "prompt": "hello"})
    follow = handle_hook(engine, "codex", {"session_id": "s", "prompt": "navigation"})
    assert "hookSpecificOutput" in follow
    with engine.connect(project) as db:
        # Both turns (cwd-bound, then follow-up without cwd) were audited in the bound project.
        assert db.execute("SELECT COUNT(*) FROM retrievals WHERE session_id='s'").fetchone()[0] == 2
    overridden = handle_hook(
        engine, "codex", {"session_id": "s", "cwd": str(root), "prompt": f"For {other}, navigation"}
    )
    assert other_id in overridden["hookSpecificOutput"]["additionalContext"]
    assert "violet" in overridden["hookSpecificOutput"]["additionalContext"]


def test_unresolved_hook_metadata_receipt_and_stop_repeats(tmp_path):
    from project_context.hooks import handle_hook

    engine, project, root = setup(tmp_path)
    result = handle_hook(
        engine, "codex", {"session_id": "unresolved", "prompt": "PRIVATE QUESTION"}
    )
    assert "receipt" in result["hookSpecificOutput"]["additionalContext"]
    with sqlite3.connect(engine.registry) as db:
        row = db.execute("select * from clarification_receipts").fetchone()
        assert "PRIVATE QUESTION" not in str(row)
    for turn in ["t1", "t2", "t2"]:
        handle_hook(
            engine,
            "codex",
            {
                "session_id": "s",
                "cwd": str(root),
                "turn_id": turn,
                "hook_event_name": "Stop",
                "last_assistant_message": "identical output",
            },
        )
    with engine.connect(project) as db:
        assert (
            db.execute("select count(*) from events where body='identical output'").fetchone()[0]
            == 2
        )


def test_generated_chat_workspace_is_not_auto_enrolled(tmp_path, monkeypatch):
    from project_context.hooks import _unsafe_workspace

    generated = Path.home() / "Documents/Codex/2026-10-29/some-chat"
    assert _unsafe_workspace(generated)


def test_export_upstream_revision_replay_cannot_revert_latest(tmp_path):
    from project_context.imports import import_export

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "messages.json"
    for revision, body in [(1, "A"), (2, "B"), (3, "A")]:
        path.write_text(json.dumps([{"id": "m", "text": body, "revision": revision}]))
        assert import_export(engine, project, path, "selected")["inserted"] == 1
    path.write_text(json.dumps([{"id": "m", "text": "A", "revision": 1}]))
    assert import_export(engine, project, path, "selected")["inserted"] == 0
    with engine.connect(project) as db:
        assert db.execute("select max(revision) from events").fetchone()[0] == 3


def test_transcript_excludes_analysis_channels_even_when_type_is_message(tmp_path):
    from project_context.imports import import_transcript

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "analysis.jsonl"
    rows = [
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "channel": "analysis",
                "content": [{"type": "output_text", "text": "PRIVATE ONE"}],
            },
        },
        {
            "type": "response_item",
            "channel": "reasoning",
            "payload": {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "PRIVATE TWO"}],
            },
        },
        {
            "type": "event_msg",
            "payload": {"type": "agent_message", "phase": "analysis", "message": "PRIVATE THREE"},
        },
        {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": "assistant",
                "channel": "final",
                "content": [{"type": "output_text", "text": "PUBLIC"}],
            },
        },
    ]
    path.write_text("\n".join(map(json.dumps, rows)))
    assert import_transcript(engine, project, path, "codex")["inserted"] == 1
    with engine.connect(project) as db:
        assert [r[0] for r in db.execute("select body from events")] == ["PUBLIC"]


def test_claude_same_uuid_reversion_has_distinct_source_position(tmp_path):
    from project_context.imports import import_transcript

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "s.jsonl"
    path.write_text(
        "\n".join(
            json.dumps(
                {"type": "user", "uuid": "same", "message": {"role": "user", "content": body}}
            )
            for body in ["A", "B", "A"]
        )
    )
    assert import_transcript(engine, project, path, "claude-code")["inserted"] == 3
    assert import_transcript(engine, project, path, "claude-code")["inserted"] == 0


def test_generic_export_excludes_hidden_channels_and_reports_omitted(tmp_path):
    from project_context.imports import import_export

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "export.json"
    path.write_text(
        json.dumps(
            [
                {"id": "a", "role": "assistant", "channel": "analysis", "text": "PRIVATE ONE"},
                {"id": "b", "role": "reasoning", "text": "PRIVATE TWO"},
                {"id": "c", "type": "thinking", "text": "PRIVATE THREE"},
                {"id": "d", "role": "assistant", "channel": "final", "text": "PUBLIC"},
            ]
        )
    )
    result = import_export(engine, project, path, "selected")
    assert result["inserted"] == 1 and result["omitted"] == 3
    with engine.connect(project) as db:
        assert [r[0] for r in db.execute("select body from events")] == ["PUBLIC"]


def test_import_preserves_historical_branch_and_unknown_branch(tmp_path):
    from project_context.imports import import_transcript

    engine, project, _ = setup(tmp_path)
    engine.record_session_scope(project, "claude-code", "s", "live-branch", "/live")
    claude = tmp_path / "claude.jsonl"
    claude.write_text(
        "\n".join(
            map(
                json.dumps,
                [
                    {
                        "type": "user",
                        "uuid": "one",
                        "sessionId": "s",
                        "gitBranch": "historical",
                        "message": {"role": "user", "content": "historical navigation"},
                    },
                    {
                        "type": "user",
                        "uuid": "two",
                        "sessionId": "s",
                        "message": {"role": "user", "content": "unknown navigation"},
                    },
                ],
            )
        )
    )
    import_transcript(engine, project, claude, "claude-code")
    codex = tmp_path / "codex.jsonl"
    codex.write_text(
        "\n".join(
            map(
                json.dumps,
                [
                    {
                        "type": "session_meta",
                        "payload": {
                            "id": "c",
                            "cwd": "/historical",
                            "git": {"branch": "codex-old"},
                        },
                    },
                    {
                        "type": "event_msg",
                        "payload": {"type": "user_message", "message": "codex navigation"},
                    },
                ],
            )
        )
    )
    import_transcript(engine, project, codex, "codex")
    with engine.connect(project) as db:
        branches = {r["body"]: r["branch"] for r in db.execute("select body,branch from events")}
    assert branches == {
        "historical navigation": "historical",
        "unknown navigation": None,
        "codex navigation": "codex-old",
    }


def test_hook_derives_git_branch_scope_and_captures_native_output(tmp_path):
    import subprocess

    from project_context.hooks import handle_hook

    engine, project, root = setup(tmp_path)
    subprocess.run(
        ["git", "-C", str(root), "init", "-b", "feature"], check=True, capture_output=True
    )
    handle_hook(
        engine,
        "codex",
        {
            "session_id": "s",
            "cwd": str(root),
            "turn_id": "one",
            "hook_event_name": "Stop",
            "last_assistant_message": "feature navigation work",
        },
    )
    assert engine.session_scope(project, "codex", "s")["branch"] == "feature"
    with engine.connect(project) as db:
        assert (
            db.execute("select branch from events where body='feature navigation work'").fetchone()[
                0
            ]
            == "feature"
        )


def test_hook_conservative_named_project_override_and_maintenance(tmp_path, monkeypatch):
    from project_context import maintenance
    from project_context.hooks import handle_hook

    engine, _project, root = setup(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    other_id = engine.register(other, "Orion")["project_id"]
    result = handle_hook(
        engine,
        "codex",
        {"session_id": "s", "cwd": str(root), "prompt": "For project Orion, continue navigation"},
    )
    assert "hookSpecificOutput" in result
    with engine.connect(other_id) as db:
        # The named override routed the lookup (and its audit row) to Orion, not the cwd project.
        assert db.execute("SELECT COUNT(*) FROM retrievals").fetchone()[0] == 1
    with engine.connect(_project) as db:
        assert db.execute("SELECT COUNT(*) FROM retrievals").fetchone()[0] == 0
    calls = []
    monkeypatch.setattr(
        maintenance,
        "maintain_context",
        lambda _engine, pid: calls.append(pid) or {"status": "pending"},
    )
    stop = handle_hook(
        engine,
        "codex",
        {
            "session_id": "s",
            "cwd": str(other),
            "hook_event_name": "Stop",
            "last_assistant_message": "done",
        },
    )
    assert calls == [other_id]
    assert "database evidence remains available" in stop["systemMessage"]


def test_hook_prepare_write_failure_uses_read_only_existing_evidence(
    tmp_path, read_only_store_during_lookup
):
    from project_context.hooks import handle_hook

    engine, project, root = setup(tmp_path)
    engine.record_event(
        project, {"source": "test", "source_id": "fact", "body": "navigation violet"}
    )
    # The hook's lookup is prompts.prepare_pointers; it never raises, so the fallback is driven by
    # a real writable-store failure (its store_failed flag), not by a raising stand-in.
    result = handle_hook(
        engine,
        "codex",
        {"session_id": "s", "cwd": str(root), "prompt": "What is the navigation color?"},
    )
    text = result["hookSpecificOutput"]["additionalContext"]
    assert read_only_store_during_lookup["read_only"] == 1
    assert "violet" in text and "degraded" in text and "unpersisted" in text
    assert len(text.encode()) <= 2000


def test_hook_delivery_audit_failure_does_not_discard_prepared_evidence(tmp_path, monkeypatch):
    from project_context.hooks import handle_hook

    engine, project, root = setup(tmp_path)
    engine.record_event(
        project, {"source": "test", "source_id": "fact", "body": "navigation violet"}
    )
    from project_context import prompts

    # The hook's lookup is prompts.prepare_pointers now; lock the store right after it.
    prepare = prompts.prepare_pointers
    original_connect = engine.connect
    prepared = False

    def connect(pid):
        if prepared:
            raise sqlite3.OperationalError("database is locked")
        return original_connect(pid)

    def prepare_then_lock(*args, **kwargs):
        nonlocal prepared
        packet = prepare(*args, **kwargs)
        prepared = True
        return packet

    monkeypatch.setattr(engine, "connect", connect)
    monkeypatch.setattr(prompts, "prepare_pointers", prepare_then_lock)
    result = handle_hook(
        engine,
        "codex",
        {"session_id": "s", "cwd": str(root), "prompt": "What is the navigation color?"},
    )
    text = result["hookSpecificOutput"]["additionalContext"]
    assert "violet" in text and "degraded" in text and "unpersisted" in text


def test_bound_projectless_transcript_matches_native_session(tmp_path):
    from project_context.imports import transcript_matches_project

    engine, project, _root = setup(tmp_path)
    workspace = tmp_path / "chat-folder"
    workspace.mkdir()
    path = workspace / "session.jsonl"
    path.write_text(
        json.dumps(
            {"type": "session_meta", "payload": {"id": "bound-session", "cwd": str(workspace)}}
        )
        + "\n"
    )
    engine.bind_session("codex", "bound-session", project)
    assert transcript_matches_project(
        engine, project, path, "codex", str(workspace), session_id="bound-session"
    )
    assert not transcript_matches_project(
        engine, project, path, "codex", str(workspace), session_id="different-session"
    )
    other = engine.register(workspace)["project_id"]
    assert other != project
    assert not transcript_matches_project(
        engine, project, path, "codex", str(workspace), session_id="bound-session"
    )


def test_claude_meta_compact_and_sidechain_rows_are_not_user_evidence(tmp_path):
    from project_context.imports import import_transcript

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "meta.jsonl"

    def row(uuid, text, **flags):
        return {
            "type": "user",
            "uuid": uuid,
            "sessionId": "s",
            "message": {"role": "user", "content": [{"type": "text", "text": text}]},
            **flags,
        }

    path.write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                row("1", "Base directory for this skill: injected", isMeta=True),
                row("2", "This session is being continued: summary", isCompactSummary=True),
                row("3", "Subagent brief written by the model", isSidechain=True),
                row("4", "What the user actually typed"),
            ]
        )
    )
    assert import_transcript(engine, project, path, "claude-code")["inserted"] == 1
    with engine.connect(project) as db:
        bodies = [r[0] for r in db.execute("select body from events")]
    assert bodies == ["What the user actually typed"]


def test_claude_history_found_for_roots_with_dots_and_underscores(tmp_path, monkeypatch):
    from project_context.engine import Engine
    from project_context.imports import discover_history

    root = tmp_path / "my_app.v2"
    root.mkdir()
    engine = Engine(tmp_path / "registry")
    project = engine.register(root)["project_id"]
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: home)
    # Claude Code encodes every non-alphanumeric path character as "-".
    encoded = "".join(c if c.isalnum() or c == "-" else "-" for c in str(root.resolve()))
    claude = home / ".claude/projects" / encoded
    claude.mkdir(parents=True)
    (claude / "s.jsonl").write_text(
        json.dumps({"type": "user", "uuid": "u", "message": {"role": "user", "content": "ours"}})
    )
    assert [entry["client"] for entry in discover_history(engine, project)] == ["claude-code"]


def test_codex_host_injected_context_is_not_user_evidence(tmp_path):
    from project_context.imports import import_transcript

    engine, project, _ = setup(tmp_path)
    path = tmp_path / "codex.jsonl"

    def said(text, role="user"):
        return {
            "type": "response_item",
            "payload": {
                "type": "message",
                "role": role,
                "content": [{"type": "input_text", "text": text}],
            },
        }

    injected = [
        "# AGENTS.md instructions\n\n<INSTRUCTIONS>rules</INSTRUCTIONS>",
        "<environment_context>\n  <cwd>/repo</cwd>\n</environment_context>",
        '<hook_prompt hook_run_id="stop:7">continue extraction</hook_prompt>',
        '<external_codex_apps_open_page>{"page_id": "x"}</external_codex_apps_open_page>',
    ]
    kept = [
        "# Files mentioned by the user:\n\n## a.py\nPlease refactor a.py",
        '<send_user_message_question_reply>[{"answer": "yes"}]',
        "A plain prompt the user typed",
    ]
    rows = [{"type": "session_meta", "payload": {"id": "s", "cwd": "/repo"}}]
    rows += [said(text) for text in injected + kept]
    rows.append({"type": "event_msg", "payload": {"type": "user_message", "message": "typed"}})
    path.write_text("\n".join(map(json.dumps, rows)))
    import_transcript(engine, project, path, "codex")
    with engine.connect(project) as db:
        bodies = {r[0] for r in db.execute("select body from events where role='user'")}
    assert bodies == {*kept, "typed"}
