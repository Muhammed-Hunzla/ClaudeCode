import hashlib
import json
import sqlite3

import pytest

from project_context import models, prompts, retrieval
from project_context.engine import Engine
from project_context.prompts import prepare_pointers
from project_context.storage import MigrationError

QUESTION = "What is the header colour on desktop?"


def make_engine(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    engine = Engine(tmp_path / "registry")
    return engine, engine.register(root)["project_id"], root


def add_header_event(engine, project):
    return engine.record_event(
        project,
        {
            "source": "test",
            "source_id": "e",
            "session_id": "s1",
            "role": "user",
            "body": "Header colour is violet on desktop",
        },
    )["event_id"]


def audit_rows(engine, project):
    with engine.connect(project) as db:
        return db.execute(
            "SELECT turn_id,status,evidence_ids,token_count FROM retrievals ORDER BY rowid"
        ).fetchall()


def prompt_count(engine, project):
    with engine.connect(project) as db:
        return db.execute("SELECT COUNT(*) FROM events WHERE source_id LIKE 'prompt:%'").fetchone()[
            0
        ]


def test_prepare_pointers_captures_and_audits_every_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("PROJECT_CONTEXT_OFF", raising=False)
    engine, project, root = make_engine(tmp_path)
    event = add_header_event(engine, project)
    skipped = prepare_pointers(engine, project, "codex", "s", "t1", "1", "ok")
    assert skipped["status"] == "skipped" and skipped["pointers"] == []
    found = prepare_pointers(engine, project, "codex", "s", "t2", "1", QUESTION)
    assert found["status"] == "ok"
    assert [p.locator for p in found["pointers"]] == [f"fetch:{event}"]
    missing = prepare_pointers(
        engine, project, "codex", "s", "t3", "1", "Refactor the payment retry queue worker"
    )
    assert missing["status"] == "no_match"
    (root / ".project-memory/context-off").write_text("")
    paused = prepare_pointers(
        engine, project, "codex", "s", "t4", "1", "What is the header colour on desktop again?"
    )
    assert paused["status"] == "paused" and paused["pointers"] == []
    with engine.connect(project) as db:
        statuses = [row[0] for row in db.execute("SELECT status FROM retrievals ORDER BY rowid")]
        ids = json.loads(
            db.execute("SELECT evidence_ids FROM retrievals WHERE turn_id='t2'").fetchone()[0]
        )
    assert statuses == ["skipped", "ok", "no_match", "paused"]
    assert prompt_count(engine, project) == 4
    assert ids == [f"fetch:{event}"]


def test_prepare_prompt_still_audits_with_shared_helpers(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    engine.record_event(
        project, {"source": "test", "source_id": "e", "session_id": "s1", "body": "header violet"}
    )
    packet = engine.prepare_prompt(project, "codex", "s", "t", "1", "header", 1000)
    assert "violet" in json.dumps(packet["evidence"])
    with engine.connect(project) as db:
        row = db.execute(
            "SELECT status,evidence_ids FROM retrievals WHERE retrieval_id=?",
            (packet["retrieval_id"],),
        ).fetchone()
    assert row["status"] == packet["status"]
    assert json.loads(row["evidence_ids"]) == [e["event_id"] for e in packet["evidence"]]


def test_prepare_prompt_stored_rows_match_snapshot(tmp_path):
    """Every column of the audit and prompt rows; volatile ids and times checked by shape."""
    engine, project, _ = make_engine(tmp_path)
    evidence = engine.record_event(
        project, {"source": "test", "source_id": "e", "session_id": "s1", "body": "header violet"}
    )["event_id"]
    session = "session-" + "ghp_" + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7d"
    keyed_session = "redacted:" + hashlib.sha256(session.encode()).hexdigest()
    packet = engine.prepare_prompt(
        project, "codex", session, "t", "1", "header " + "x" * 9000, 1000
    )
    with engine.connect(project) as db:
        audit = dict(db.execute("SELECT * FROM retrievals").fetchone())
        event = dict(db.execute("SELECT * FROM events WHERE source_id='prompt:t:1'").fetchone())
    assert audit.pop("retrieval_id") == packet["retrieval_id"]
    assert isinstance(audit.pop("latency_ms"), float)
    assert audit.pop("created_at").endswith("+00:00")
    assert audit == {
        "client": "codex",
        "session_id": keyed_session,
        "turn_id": "t",
        "prompt_revision": "1",
        "project_revision": 2,
        "evidence_ids": json.dumps([evidence]),
        "status": "ok",
        "token_count": packet["token_count"],
        "router_revision": "2",
        "topic_ids": '["navigation"]',
        "delivery_receipt": None,
    }
    assert event.pop("event_id")
    assert event.pop("captured_at").endswith("+00:00")
    body = event.pop("body")
    assert len(body) == 8054 and body.startswith("header xxx")
    metadata = json.loads(event.pop("metadata"))
    assert metadata.pop("_event_fingerprint")
    assert metadata == {
        "branch": None,
        "role": "user",
        "session_id": "session-[REDACTED:github-token]",
        "source": "codex",
        "source_id": "prompt:t:1",
    }
    assert event == {
        "source": "codex",
        "source_id": "prompt:t:1",
        "session_id": keyed_session,
        "role": "user",
        "content_hash": "ec4d4294b28e213d67225e8fd671e84722a653e3cbd05f11469ac3e4383b8197",
        "revision": 1,
        "event_time": None,
        "redacted": 1,
        "source_status": "current",
        "branch": None,
        "quarantined": 0,
    }


@pytest.mark.parametrize("prompt", [None, 5, b"x"])
def test_non_string_prompt_is_skipped_without_raising(tmp_path, prompt):
    engine, project, _ = make_engine(tmp_path)
    result = prepare_pointers(engine, project, "codex", "s", "t", "1", prompt)
    assert result["status"] == "skipped" and result["pointers"] == []
    assert result["audit_persisted"] is True


@pytest.mark.parametrize("error", [KeyError("k"), TypeError("t"), AttributeError("a")])
def test_unexpected_lookup_error_degrades(tmp_path, monkeypatch, error):
    engine, project, _ = make_engine(tmp_path)

    def broken(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(retrieval, "pointers", broken)
    result = prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert result["status"] == "degraded" and result["pointers"] == []
    assert result["warnings"] == [f"pointer lookup unavailable: {type(error).__name__}"]


@pytest.mark.parametrize("target", ["should_skip", "context_paused"])
def test_gate_errors_degrade(tmp_path, monkeypatch, target):
    engine, project, _ = make_engine(tmp_path)

    def broken(*_args):
        raise RuntimeError("gate broken")

    monkeypatch.setattr(retrieval, target, broken)
    result = prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert result["status"] == "degraded" and result["pointers"] == []
    assert result["warnings"] == ["context lookup failed: RuntimeError"]


def test_audit_runtime_error_never_raises(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    add_header_event(engine, project)

    def broken(*_args, **_kwargs):
        raise RuntimeError("audit broken")

    monkeypatch.setattr(prompts, "_audit", broken)
    result = prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert result["status"] == "ok" and result["pointers"]
    assert result["audit_persisted"] is False
    assert result["warnings"] == ["audit not persisted: RuntimeError"]


def test_mark_failure_after_render_keeps_ok_with_warning(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    event = add_header_event(engine, project)

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(retrieval, "mark_shown", locked)
    result = prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert result["status"] == "ok"
    assert [p.locator for p in result["pointers"]] == [f"fetch:{event}"]
    assert f"fetch:{event}" in result["block"]
    assert result["warnings"] == ["pointers not marked shown: OperationalError"]


def test_mark_false_leaves_marking_to_the_caller(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_header_event(engine, project)
    result = prepare_pointers(engine, project, "codex", "s", "t1", "1", QUESTION, mark=False)
    assert [p.locator for p in result["pointers"]] == [f"fetch:{event}"]
    assert retrieval.shown_locators(engine, project, "codex", "s") == set()
    again = prepare_pointers(engine, project, "codex", "s", "t2", "1", QUESTION, mark=False)
    assert again["status"] == "ok"


def test_mark_default_marks_shown(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_header_event(engine, project)
    prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert retrieval.shown_locators(engine, project, "codex", "s") == {f"fetch:{event}"}


def test_continuation_prompt_is_captured_but_skipped(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    add_header_event(engine, project)
    continuation = models.STOP_CONTINUATIONS[0] + " " + QUESTION
    result = prepare_pointers(engine, project, "codex", "s", "t", "1", continuation)
    assert result["status"] == "skipped" and result["pointers"] == []
    assert prompt_count(engine, project) == 1


def test_ok_result_carries_the_rendered_block_and_audit_receipt(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_header_event(engine, project)
    found = prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert found["audit_persisted"] is True
    assert found["block"] == retrieval.render_pointers(project, "ok", found["pointers"])
    assert f"fetch:{event}" in found["block"]
    (row,) = audit_rows(engine, project)
    assert row["token_count"] == len(found["block"].encode())


def test_skipped_and_paused_turns_render_nothing(tmp_path):
    engine, project, root = make_engine(tmp_path)
    add_header_event(engine, project)
    assert prepare_pointers(engine, project, "codex", "s", "t1", "1", "ok")["block"] == ""
    (root / ".project-memory/context-off").write_text("")
    paused = prepare_pointers(engine, project, "codex", "s", "t2", "1", QUESTION)
    assert paused["block"] == "" and paused["warnings"] == []
    assert [row["token_count"] for row in audit_rows(engine, project)] == [0, 0]


def test_pointers_shown_once_per_session(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    add_header_event(engine, project)
    first = prepare_pointers(engine, project, "codex", "s", "t1", "1", QUESTION)
    again = prepare_pointers(engine, project, "codex", "s", "t2", "1", QUESTION)
    assert first["status"] == "ok" and again["status"] == "no_match"


@pytest.mark.parametrize(
    "error",
    [
        sqlite3.OperationalError("database is locked"),
        MigrationError("rolled back"),
        ValueError("unknown project"),
    ],
)
def test_lookup_failure_degrades_without_raising(tmp_path, monkeypatch, error):
    engine, project, _ = make_engine(tmp_path)
    add_header_event(engine, project)

    def broken(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(retrieval, "pointers", broken)
    result = prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert result["status"] == "degraded"
    assert result["pointers"] == [] and result["block"] == ""
    assert result["warnings"] == [f"pointer lookup unavailable: {type(error).__name__}"]
    assert str(error) not in " ".join(result["warnings"])
    assert [row["status"] for row in audit_rows(engine, project)] == ["degraded"]


def test_unknown_project_is_degraded_without_raising(tmp_path):
    engine, _, _ = make_engine(tmp_path)
    result = prepare_pointers(engine, "no-such-project", "codex", "s", "t", "1", QUESTION)
    assert result["status"] == "degraded"
    assert result["pointers"] == [] and result["block"] == ""
    assert result["audit_persisted"] is False
    assert result["warnings"] == ["project unavailable: ValueError"]


def test_locked_store_on_capture_and_audit_never_raises(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(prompts, "_record_prompt", locked)
    monkeypatch.setattr(prompts, "_audit", locked)
    result = prepare_pointers(engine, project, "codex", "s", "t", "1", "ok")
    assert result["status"] == "skipped"
    assert result["audit_persisted"] is False
    assert result["warnings"] == [
        "prompt not captured: OperationalError",
        "audit not persisted: OperationalError",
    ]


def test_space_notices_reach_warnings(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    add_header_event(engine, project)

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("space store broken")

    monkeypatch.setattr(retrieval.spaces, "space_for_path", unavailable)
    result = prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert result["status"] == "no_match" and result["pointers"] == []
    assert result["warnings"] == [retrieval.SPACE_UNAVAILABLE]


def test_refresh_deferred_warning_reaches_warnings(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    add_header_event(engine, project)
    monkeypatch.setattr(retrieval, "_graph_deferred", lambda *_args: True)
    result = prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert result["status"] == "ok"
    assert any(w.startswith("code graph index deferred:") for w in result["warnings"])


def test_prompt_path_never_runs_the_uncapped_refresh(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    add_header_event(engine, project)
    caps = []
    real = retrieval.refresh_indexes

    def spy(engine_, project_id, max_graph_bytes=None):
        caps.append(max_graph_bytes)
        return real(engine_, project_id, max_graph_bytes)

    monkeypatch.setattr(retrieval, "refresh_indexes", spy)
    prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert caps == [retrieval.PROMPT_GRAPH_BYTES]


def test_pointers_stay_eligible_when_render_fails(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    event = add_header_event(engine, project)

    real_render = retrieval.render_pointers
    failing = [True]

    def flaky_render(*args):
        if failing.pop():
            raise ValueError("render failed")
        return real_render(*args)

    failing.insert(0, False)
    monkeypatch.setattr(retrieval, "render_pointers", flaky_render)
    failed = prepare_pointers(engine, project, "codex", "s", "t1", "1", QUESTION)
    assert failed["status"] == "degraded" and failed["pointers"] == []
    assert failed["warnings"] == ["pointer lookup unavailable: ValueError"]
    assert retrieval.shown_locators(engine, project, "codex", "s") == set()
    retry = prepare_pointers(engine, project, "codex", "s", "t2", "1", QUESTION)
    assert [p.locator for p in retry["pointers"]] == [f"fetch:{event}"]
    assert retrieval.shown_locators(engine, project, "codex", "s") == {f"fetch:{event}"}


def test_pointer_query_applied_once(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    add_header_event(engine, project)
    calls = []
    real = retrieval.pointer_query

    def spy(prompt):
        calls.append(prompt)
        return real(prompt)

    monkeypatch.setattr(retrieval, "pointer_query", spy)
    prepare_pointers(engine, project, "codex", "s", "t", "1", QUESTION)
    assert calls == [QUESTION]
