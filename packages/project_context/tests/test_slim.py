"""`project-context slim`: shrink an existing store without losing ids or provenance."""

import json
import sqlite3

import pytest

from project_context import cli, operations, slim
from project_context.hooks import handle_hook
from project_context.knowledge import record_observation

WHOLE_FILE = (
    "def billing_total(items):\n    return sum(items)\n" * 700
)  # ~33 KB, like live Edit rows


def _legacy_tool_event(engine, project, source_id, tool, response):
    """A PostToolUse event as older captures stored it: the whole tool response as JSON."""
    return engine.record_event(
        project,
        {
            "source": "claude-code",
            "session_id": "old",
            "source_id": source_id,
            "role": "tool",
            "body": response if isinstance(response, str) else json.dumps(response),
            "metadata": {"hook_event": "PostToolUse", "tool_name": tool},
        },
    )["event_id"]


def _synthetic_store(engine, project):
    """Ten Edit rows with whole files, ten long Bash outputs, five AGENTS.md blocks (indexed as an
    older store indexed them), one observation event and real user evidence."""
    ids: dict[str, list[str]] = {"edit": [], "bash": [], "agents": []}
    for index in range(10):
        ids["edit"].append(
            _legacy_tool_event(
                engine,
                project,
                f"edit-{index}",
                "Edit",
                {
                    "filePath": f"/repo/src/billing_{index}.py",
                    "oldString": "x",
                    "newString": WHOLE_FILE,
                    "originalFile": WHOLE_FILE,
                    "structuredPatch": [{"lines": WHOLE_FILE.splitlines()}],
                },
            )
        )
        ids["bash"].append(
            _legacy_tool_event(
                engine,
                project,
                f"bash-{index}",
                "Bash",
                {"stdout": f"collected tests run {index}\n" + "ok\n" * 6000, "exit_code": 0},
            )
        )
    small = _legacy_tool_event(engine, project, "small", "Bash", "tiny")
    ids["small"] = [small]
    for index in range(5):
        event = engine.record_event(
            project,
            {
                "source": "codex",
                "session_id": f"codex-{index}",
                "source_id": f"agents-{index}",
                "role": "user",
                "body": f"# AGENTS.md instructions for /repo\n\nRule {index} " + "policy " * 400,
            },
        )["event_id"]
        ids["agents"].append(event)
    with engine.connect(project) as db:
        for event_id in ids["agents"]:
            body = db.execute("SELECT body FROM events WHERE event_id=?", (event_id,)).fetchone()
            db.execute("INSERT INTO events_fts(event_id,body) VALUES(?,?)", (event_id, body[0]))
    user = engine.record_event(
        project,
        {
            "source": "codex",
            "session_id": "s",
            "source_id": "u1",
            "role": "user",
            "body": "Billing totals must round half up",
        },
    )["event_id"]
    ids["user"] = [user]
    ids["record"] = [
        engine.record_decision(
            project, "Billing totals round half up", [user, ids["edit"][0], ids["bash"][0]]
        )["record_id"]
    ]

    record_observation(engine, project, "outcome", "Observed run", "Observed body " * 300, "obs-1")
    return ids


def _events(engine, project):
    with engine.connect(project) as db:
        return {row["event_id"]: dict(row) for row in db.execute("SELECT * FROM events")}


def _indexed(engine, project):
    with engine.connect(project) as db:
        return {row[0] for row in db.execute("SELECT event_id FROM events_fts")}


def _backups(engine, project):
    folder = engine.project_root(project) / ".project-memory" / "backups"
    return sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []


def test_preview_counts_and_changes_nothing(store):
    e, p = store
    ids = _synthetic_store(e, p)
    before = _events(e, p)
    result = slim.slim(e, p)
    assert result["dry_run"] is True
    assert result["tool_events"] == 20  # the small row would not shrink
    assert result["injected_unindexed"] == 5
    assert result["tool_body_bytes_after"] < result["tool_body_bytes_before"] / 10
    assert _events(e, p) == before
    assert set(ids["agents"]) <= _indexed(e, p)
    assert _backups(e, p) == []


def test_apply_shrinks_and_keeps_ids_provenance_and_search(store, capsys):
    e, p = store
    ids = _synthetic_store(e, p)
    before = _events(e, p)
    result = slim.slim(e, p, dry_run=False)
    after = _events(e, p)
    # Sizes for the task report (pytest -s shows them).
    print(
        "SLIM_SIZES",
        json.dumps({k: result[k] for k in result if "bytes" in k or k == "tool_events"}),
    )
    assert result["backup"] and len(_backups(e, p)) == 1
    assert result["vacuumed"] is True and result["wal_truncated"] is True
    assert result["file_bytes_after"] < result["file_bytes_before"]
    assert set(after) == set(before)  # every event id kept
    for event_id in after:
        kept = ("revision", "content_hash", "metadata", "source_id", "role", "captured_at")
        assert {k: after[event_id][k] for k in kept} == {k: before[event_id][k] for k in kept}
    for event_id in ids["edit"]:
        assert after[event_id]["body"].startswith("Changed files (paths only): /repo/src/billing_")
    for event_id in ids["bash"]:
        body = after[event_id]["body"]
        assert body.startswith("Tool: Bash\nStatus: exit 0\nResult: collected tests run")
        assert len(body.encode()) < 2200
    assert after[ids["small"][0]]["body"] == before[ids["small"][0]]["body"]
    observed = [row for row in after.values() if row["source_id"] == "obs-1"]
    assert observed[0]["body"] == "Observed body " * 300  # observations are not tool captures
    for event_id in ids["agents"]:
        assert after[event_id]["body"] == before[event_id]["body"]  # kept, only unindexed
    assert _indexed(e, p).isdisjoint(ids["agents"])
    # Records still fetch their evidence ids.
    (record,) = [
        row for row in e.fetch_evidence(p, ids["record"])["evidence"] if "record_id" in row
    ]
    cited = json.loads(record["source_event_ids"])
    assert set(cited) == {ids["user"][0], ids["edit"][0], ids["bash"][0]}
    packet = e.fetch_evidence(p, cited, budget_tokens=20000)
    fetched = {row["event_id"] for row in packet["evidence"]}
    assert fetched == set(cited)
    # Search finds the summaries (FTS rebuilt) and no longer the dropped bodies.
    found = {row["event_id"] for row in e.search_context(p, "billing_3")["evidence"]}
    assert ids["edit"][3] in found
    assert e.search_context(p, "originalFile structuredPatch")["evidence"] == []
    assert not any(
        row["event_id"] in ids["agents"] for row in e.search_context(p, "policy")["evidence"]
    )


def test_second_run_is_a_no_op(store):
    e, p = store
    _synthetic_store(e, p)
    slim.slim(e, p, dry_run=False)
    bodies = {k: v["body"] for k, v in _events(e, p).items()}
    again = slim.slim(e, p, dry_run=False)
    assert again["nothing_to_do"] is True
    assert again["tool_events"] == 0 and again["injected_unindexed"] == 0
    assert "backup" not in again and len(_backups(e, p)) == 1
    assert {k: v["body"] for k, v in _events(e, p).items()} == bodies


def test_write_rows_without_recoverable_paths_are_left_as_they_are(store):
    e, p = store
    patch_text = "Success. Updated the following files:\nM src/billing.py\n" + "M src/x.py\n" * 40
    plain = _legacy_tool_event(e, p, "patch-plain", "apply_patch", patch_text)
    pathless = _legacy_tool_event(
        e, p, "edit-pathless", "Edit", {"oldString": "x", "newString": WHOLE_FILE[:2000]}
    )
    before = _events(e, p)
    assert slim.slim(e, p)["tool_events"] == 0
    result = slim.slim(e, p, dry_run=False)
    assert result["nothing_to_do"] is True
    after = _events(e, p)
    for event_id in (plain, pathless):
        assert after[event_id]["body"] == before[event_id]["body"]
        assert "unknown" not in after[event_id]["body"]


def test_new_captures_need_no_slimming(store):
    e, p = store
    handle_hook(
        e,
        "claude-code",
        {
            "hook_event_name": "PostToolUse",
            "session_id": "s",
            "project_ref": p,
            "tool_name": "Bash",
            "tool_input": {"command": "pytest"},
            "tool_response": {"stdout": "ok\n" * 5000},
        },
    )
    assert slim.slim(e, p)["nothing_to_do"] is True


def test_refuses_while_another_writer_holds_the_store(store):
    e, p = store
    _synthetic_store(e, p)
    path = e.project_root(p) / ".project-memory" / "memory.sqlite"
    writer = sqlite3.connect(path)
    writer.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(slim.StoreBusy, match="changed nothing"):
            slim.slim(e, p, dry_run=False)
    finally:
        writer.rollback()
        writer.close()
    assert _backups(e, p) == []
    assert slim.slim(e, p)["tool_events"] == 20


def test_refuses_when_the_backup_fails(store, monkeypatch):
    e, p = store
    _synthetic_store(e, p)
    before = _events(e, p)

    def broken(engine, project_id):
        raise OSError("disk full")

    monkeypatch.setattr(operations, "backup", broken)
    with pytest.raises(RuntimeError, match="Backup before slim failed"):
        slim.slim(e, p, dry_run=False)
    assert _events(e, p) == before


def test_cli_preview_then_apply(store, capsys):
    e, p = store
    _synthetic_store(e, p)
    common = ["--registry", str(e.registry_dir)]
    assert cli.main(common + ["slim", p]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["dry_run"] is True
    assert "Preview (nothing changed)" in captured.err and "--yes" in captured.err
    assert f"run: project-context slim {p} --yes" in captured.err
    assert cli.main(common + ["slim", p, "--any-space"]) == 0
    assert f"run: project-context slim {p} --any-space --yes" in capsys.readouterr().err
    assert cli.main(common + ["slim", p, "--yes"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["tool_events"] == 20
    assert captured.err.startswith("Slimmed 20 tool events")
    assert cli.main(common + ["slim", p, "--yes"]) == 0
    assert "Nothing to slim" in capsys.readouterr().err
