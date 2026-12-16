import io
import json
import sqlite3
import sys
import time
import types
from datetime import UTC, datetime

import pytest

import project_context
from project_context import (
    cli,
    continuity,
    hooks,
    knowledge,
    maintenance,
    models,
    retrieval,
    session_log,
    spaces,
    storage,
    verify_gate,
)
from project_context.extraction_lifecycle import CONTINUATION
from project_context.hooks import handle_hook

CLIENTS = ["claude-code", "codex"]


def prompt(engine, root, client, text="edit a", session="s"):
    payload = {"hook_event_name": "UserPromptSubmit", "session_id": session, "cwd": str(root)}
    payload["prompt"] = text
    return handle_hook(engine, client, payload)


def stop(engine, root, client, session="s"):
    return handle_hook(
        engine,
        client,
        {
            "hook_event_name": "Stop",
            "session_id": session,
            "cwd": str(root),
            "last_assistant_message": "done",
        },
    )


def edit(root, value=2):
    (root / "src" / "a.py").write_text(f"x = {value}\n")


def boom(*_args, **_kwargs):
    raise RuntimeError("boom")


@pytest.fixture
def no_extraction_gate(monkeypatch):
    monkeypatch.setattr(hooks, "stop_gate", lambda *a, **k: {})


@pytest.mark.parametrize("client", CLIENTS)
def test_a_failing_check_blocks_before_the_record_check(git_project, fake_spaces, client):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "false", None, False)
    prompt(engine, root, client)
    edit(root)
    out = stop(engine, root, client)
    assert out["decision"] == "block" and "Verification failed" in out["reason"]
    assert continuity.turn_state(engine, project, client, "s")["blocks"] == 0


@pytest.mark.parametrize("client", CLIENTS)
def test_record_check_blocks_once_before_the_extraction_gate(git_project, fake_spaces, client):
    engine, root, _ = git_project
    prompt(engine, root, client)
    edit(root)
    first = stop(engine, root, client)
    assert first["decision"] == "block"
    assert first["reason"].startswith(continuity.RECORD_CONTINUATION)
    if client == "codex":
        prompt(engine, root, client, first["reason"])
    second = stop(engine, root, client)
    assert "Record check: finished without a resume-note update" in second["systemMessage"]
    assert second.get("decision") != "block" or second["reason"].startswith(CONTINUATION)


@pytest.mark.parametrize("client", CLIENTS)
def test_record_continuation_prompt_keeps_the_turn_snapshots(
    git_project, fake_spaces, no_extraction_gate, client
):
    engine, root, project = git_project
    prompt(engine, root, client)
    edit(root)
    first = stop(engine, root, client)
    before = verify_gate.turn_snapshot(engine, project, client, "s")
    prompt(engine, root, client, first["reason"])
    assert verify_gate.turn_snapshot(engine, project, client, "s") == before
    assert continuity.turn_state(engine, project, client, "s")["blocks"] == 1
    assert "decision" not in stop(engine, root, client)


@pytest.mark.parametrize("client", CLIENTS)
def test_docs_only_turn_passes_the_record_check(
    git_project, fake_spaces, no_extraction_gate, client
):
    engine, root, _ = git_project
    prompt(engine, root, client)
    (root / "README.md").write_text("docs\n")
    out = stop(engine, root, client)
    assert "decision" not in out and "Record check" not in json.dumps(out)


@pytest.mark.parametrize("client", CLIENTS)
def test_updated_note_passes_and_gets_the_hook_header(
    git_project, fake_spaces, no_extraction_gate, write_resume, client
):
    engine, root, _ = git_project
    prompt(engine, root, client)
    edit(root)
    write_resume(root)
    out = stop(engine, root, client)
    assert "decision" not in out
    header, _ = continuity.split_note(continuity.resume_path(root, "main").read_text())
    assert header["client"] == client and header["session"] == "s"


@pytest.mark.parametrize("client", CLIENTS)
def test_record_check_crash_is_visible_and_never_blocks(
    git_project, fake_spaces, no_extraction_gate, monkeypatch, client
):
    engine, root, _ = git_project
    monkeypatch.setattr(continuity, "check_stop", boom)
    prompt(engine, root, client)
    edit(root)
    out = stop(engine, root, client)
    assert out.get("decision") != "block"
    assert "record check unavailable: RuntimeError" in out["systemMessage"]
    assert "boom" not in out["systemMessage"]


def test_record_check_crash_still_reaches_the_extraction_gate(
    git_project, fake_spaces, monkeypatch
):
    engine, root, _ = git_project
    monkeypatch.setattr(continuity, "check_stop", boom)
    monkeypatch.setattr(hooks, "stop_gate", lambda *a, **k: {"systemMessage": "gate ran"})
    prompt(engine, root, "codex")
    edit(root)
    out = stop(engine, root, "codex")
    assert "record check unavailable: RuntimeError" in out["systemMessage"]
    assert "gate ran" in out["systemMessage"]


def test_stop_messages_are_merged_without_duplicates(
    git_project, fake_spaces, no_extraction_gate, monkeypatch
):
    engine, root, _ = git_project
    same = {"systemMessage": "same notice"}
    monkeypatch.setattr(verify_gate, "check_stop", lambda *a, **k: dict(same))
    monkeypatch.setattr(continuity, "check_stop", lambda *a, **k: dict(same))
    prompt(engine, root, "claude-code")
    out = stop(engine, root, "claude-code")
    assert out["systemMessage"].count("same notice") == 1


@pytest.mark.parametrize("client", CLIENTS)
def test_stop_logs_the_turn_and_renders_the_daily_note(
    git_project, fake_spaces, no_extraction_gate, write_resume, client
):
    engine, root, project = git_project
    space, spaces = fake_spaces
    prompt(engine, root, client)
    edit(root)
    write_resume(root)
    stop(engine, root, client)
    row = session_log.last_turn(engine, project, client, "s")
    assert row["verify_result"] == "no_command" and row["resume_updated"] == 1
    assert json.loads(row["changed_paths"]) == ["src/a.py"]
    # A personal daily note is the repo's own (ADR 0015).
    daily = spaces.notes_space(space, root).daily_dir / f"{datetime.now(UTC).date().isoformat()}.md"
    assert f"· {client} · verify no_command · resume updated" in daily.read_text()


@pytest.mark.parametrize("client", CLIENTS)
def test_session_log_failure_is_visible(
    git_project, fake_spaces, no_extraction_gate, monkeypatch, client
):
    engine, root, _ = git_project
    monkeypatch.setattr(session_log, "record_turn", boom)
    prompt(engine, root, client)
    out = stop(engine, root, client)
    assert "session log unavailable: RuntimeError" in out["systemMessage"]
    assert "boom" not in out["systemMessage"]


def test_daily_note_failure_shows_only_the_exception_name(
    git_project, fake_spaces, no_extraction_gate, monkeypatch, tmp_path
):
    engine, root, _ = git_project
    secret_path = str(tmp_path / "private" / "daily.md")

    def unsafe(*_args, **_kwargs):
        raise OSError(f"daily note path is unsafe or not writable: {secret_path}")

    monkeypatch.setattr(session_log, "render_daily", unsafe)
    prompt(engine, root, "codex")
    out = stop(engine, root, "codex")
    assert "daily note unavailable: OSError" in out["systemMessage"]
    assert "session log unavailable" not in out["systemMessage"]
    assert secret_path not in json.dumps(out) and "unsafe" not in json.dumps(out)


@pytest.mark.parametrize("client", CLIENTS)
def test_sealed_pin_logs_and_renders_nothing_without_a_message(
    git_project, fake_spaces, no_extraction_gate, write_resume, monkeypatch, client
):
    engine, root, project = git_project
    space, spaces = fake_spaces
    sealed = spaces.make_space("invalid:walled", "company", space.root)
    monkeypatch.setattr(spaces, "pinned_space", lambda engine, project, client, session: sealed)
    calls = []
    for name in ("record_turn", "render_daily"):
        real = getattr(session_log, name)

        def spy(*args, _real=real, _name=name, **kwargs):
            calls.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(session_log, name, spy)
    prompt(engine, root, client)
    edit(root)
    write_resume(root)
    out = stop(engine, root, client)
    assert calls == ["record_turn", "render_daily"]  # the hook ran both; the pin made them no-ops
    assert "unavailable" not in json.dumps(out)
    assert session_log.last_turn(engine, project, client, "s") is None
    assert not space.daily_dir.exists() or not list(space.daily_dir.glob("*.md"))


def test_resume_snapshot_failure_is_a_warning_and_is_cleared(git_project, fake_spaces, monkeypatch):
    engine, root, project = git_project
    prompt(engine, root, "claude-code", session="s")
    monkeypatch.setattr(continuity, "begin_turn", boom)
    out = prompt(engine, root, "claude-code", session="s")
    assert "resume-note snapshot unavailable" in json.dumps(out)
    assert continuity.turn_state(engine, project, "claude-code", "s") is None


def outcomes(engine, project):
    with engine.connect(project) as db:
        return [
            dict(row)
            for row in db.execute("SELECT title,status,body FROM records WHERE kind='outcome'")
        ]


def records_revision(engine, project):
    with engine.connect(project) as db:
        row = db.execute(
            "SELECT value FROM metadata WHERE key=?", (knowledge.RECORDS_REVISION_KEY,)
        ).fetchone()
    return row[0] if row else None


@pytest.mark.parametrize("client", CLIENTS)
def test_passing_verify_records_an_observed_outcome(
    git_project, fake_spaces, no_extraction_gate, write_resume, client
):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "true", None, False)
    revision = records_revision(engine, project)
    prompt(engine, root, client)
    edit(root)
    write_resume(root)
    out = stop(engine, root, client)
    assert "Verified: `true` passed" in json.dumps(out)
    [row] = outcomes(engine, project)
    assert (row["title"], row["status"]) == ("verify passed: true", "observed")
    assert "Proof: .project-memory/proofs/" in row["body"] and "passed" in row["body"]
    assert str(root) not in row["body"]
    assert records_revision(engine, project) != revision


def test_observation_evidence_ref_is_relative_to_the_project(
    git_project, fake_spaces, no_extraction_gate, write_resume, monkeypatch
):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "true", None, False)
    seen = []
    monkeypatch.setattr(knowledge, "record_observation", lambda *a, **k: seen.append(k))
    prompt(engine, root, "codex")
    edit(root)
    write_resume(root)
    stop(engine, root, "codex")
    [call] = seen
    assert call["evidence_ref"].startswith(".project-memory/proofs/")
    assert call["evidence_ref"].endswith("-codex.md")
    assert (root / call["evidence_ref"]).is_file()


def test_failed_verify_records_no_observation(git_project, fake_spaces):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "false", None, False)
    prompt(engine, root, "codex")
    edit(root)
    assert stop(engine, root, "codex")["decision"] == "block"
    assert outcomes(engine, project) == []


def test_observation_failure_is_visible_and_never_blocks(
    git_project, fake_spaces, no_extraction_gate, write_resume, monkeypatch
):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "true", None, False)
    monkeypatch.setattr(knowledge, "record_observation", boom)
    prompt(engine, root, "codex")
    edit(root)
    write_resume(root)
    out = stop(engine, root, "codex")
    assert "verify observation unavailable: RuntimeError" in json.dumps(out)
    assert "Verification failed" not in json.dumps(out)


@pytest.mark.parametrize("client", CLIENTS)
def test_changelog_line_after_a_pass_does_not_rerun_the_check(
    git_project, fake_spaces, no_extraction_gate, write_resume, monkeypatch, client
):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "true", None, False)
    runs = []
    real_run = verify_gate._run

    def counted(*args, **kwargs):
        runs.append(args)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(verify_gate, "_run", counted)
    prompt(engine, root, client)
    edit(root)
    write_resume(root)
    first = stop(engine, root, client)
    assert first["decision"] == "block" and "CHANGELOG" in first["reason"]
    if client == "codex":
        prompt(engine, root, client, first["reason"])
    with (root / "CHANGELOG.md").open("a") as changelog:
        changelog.write("- [Hooks] wired the record check\n")
    second = stop(engine, root, client)
    assert "decision" not in second and "Record check" not in json.dumps(second)
    assert len(runs) == 1
    row = session_log.last_turn(engine, project, client, "s")
    assert row["verify_result"] == "passed"


def test_every_stop_continuation_prefix_is_listed_once():
    assert models.STOP_CONTINUATIONS == (
        CONTINUATION,
        continuity.RECORD_CONTINUATION,
        verify_gate.VERIFY_CONTINUATION,
    )
    assert len(set(models.STOP_CONTINUATIONS)) == 3


@pytest.mark.parametrize(
    "text, expected",
    [
        (verify_gate.VERIFY_CONTINUATION + "x", True),
        ("\n  " + continuity.RECORD_CONTINUATION + "x", True),
        ("\t" + CONTINUATION, True),
        ("please continue", False),
        ("x " + verify_gate.VERIFY_CONTINUATION, False),
    ],
)
def test_is_continuation_ignores_leading_whitespace(text, expected):
    assert models.is_continuation(text) is expected


def test_a_replay_with_leading_whitespace_keeps_the_turn(
    git_project, fake_spaces, no_extraction_gate, write_resume
):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "false", None, False)
    prompt(engine, root, "codex")
    edit(root)
    write_resume(root)
    first = stop(engine, root, "codex")
    before = verify_gate.turn_snapshot(engine, project, "codex", "s")
    prompt(engine, root, "codex", "\n  " + first["reason"])
    assert verify_gate.turn_snapshot(engine, project, "codex", "s") == before
    stop(engine, root, "codex")
    assert verify_gate.turn_snapshot(engine, project, "codex", "s")["blocks"] == 2


@pytest.mark.parametrize("client", CLIENTS)
def test_verify_block_replay_keeps_counting_to_the_cap(
    git_project, fake_spaces, no_extraction_gate, write_resume, client
):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "false", None, False)
    prompt(engine, root, client)
    edit(root)
    write_resume(root)  # the record check is satisfied; only the verify gate blocks here
    for attempt in range(1, verify_gate.MAX_BLOCKS + 1):
        out = stop(engine, root, client)
        assert out["decision"] == "block", attempt
        assert out["reason"].startswith(verify_gate.VERIFY_CONTINUATION)
        assert verify_gate.turn_snapshot(engine, project, client, "s")["blocks"] == attempt
        if client == "codex":
            replay = prompt(engine, root, client, out["reason"])
            assert verify_gate.turn_snapshot(engine, project, client, "s")["blocks"] == attempt
            assert "claim_extraction" in json.dumps(replay)  # the directive is still delivered
    last = stop(engine, root, client)
    assert "decision" not in last
    assert f"Not verified after {verify_gate.MAX_BLOCKS} attempts" in last["systemMessage"]


def test_verify_replay_does_not_reset_the_extraction_turn(git_project, fake_spaces, monkeypatch):
    engine, root, project = git_project
    resets = []
    real = hooks.begin_turn
    monkeypatch.setattr(hooks, "begin_turn", lambda *a, **k: (resets.append(1), real(*a, **k))[1])
    verify_gate.command_config(engine, project, "false", None, False)
    prompt(engine, root, "codex")
    edit(root)
    out = stop(engine, root, "codex")
    prompt(engine, root, "codex", out["reason"])
    assert resets == [1]


@pytest.mark.parametrize("client", CLIENTS)
def test_verify_replay_after_a_record_block_cannot_block_the_record_check_again(
    git_project, fake_spaces, no_extraction_gate, client
):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "test ! -f broken", None, False)
    prompt(engine, root, client)
    edit(root)
    first = stop(engine, root, client)
    assert first["reason"].startswith(continuity.RECORD_CONTINUATION)
    if client == "codex":
        prompt(engine, root, client, first["reason"])
    edit(root, 3)
    (root / "broken").write_text("x\n")
    second = stop(engine, root, client)
    assert second["reason"].startswith(verify_gate.VERIFY_CONTINUATION)
    if client == "codex":
        prompt(engine, root, client, second["reason"])
    (root / "broken").unlink()
    third = stop(engine, root, client)
    assert "decision" not in third
    assert "Record check: finished without" in third["systemMessage"]
    assert continuity.turn_state(engine, project, client, "s")["blocks"] == 1


def _break_module(monkeypatch, name):
    monkeypatch.delattr(project_context, name)
    monkeypatch.setitem(sys.modules, f"project_context.{name}", None)


@pytest.mark.parametrize(
    "module, prompt_warning, stop_message",
    [
        ("continuity", "resume-note snapshot unavailable", "record check unavailable"),
        ("verify_gate", "verification snapshot unavailable", "verification unavailable"),
        ("session_log", None, "session log unavailable"),
        ("knowledge", None, "verify observation unavailable"),
    ],
)
def test_a_broken_module_import_never_escapes_the_hook(
    git_project,
    fake_spaces,
    no_extraction_gate,
    write_resume,
    monkeypatch,
    module,
    prompt_warning,
    stop_message,
):
    engine, root, project = git_project
    verify_gate.command_config(engine, project, "true", None, False)
    if prompt_warning is None:
        prompt(engine, root, "codex")
    write_resume(root)
    _break_module(monkeypatch, module)
    if prompt_warning is not None:
        assert prompt_warning in json.dumps(prompt(engine, root, "codex"))
    edit(root)
    out = stop(engine, root, "codex")
    # ModuleNotFoundError is the ImportError subclass a missing module raises.
    stop_message += ": ModuleNotFoundError"
    assert stop_message in out["systemMessage"]


def test_snapshot_warnings_survive_the_warning_caps(git_project, fake_spaces, monkeypatch):
    engine, root, _ = git_project
    monkeypatch.setattr(hooks, "_capture", lambda *a, **k: (["w1", "w2", "w3"], False))
    monkeypatch.setattr(verify_gate, "begin_turn", boom)
    monkeypatch.setattr(continuity, "begin_turn", boom)
    for client in CLIENTS:
        text = json.dumps(prompt(engine, root, client))
        assert "verification snapshot unavailable" in text
        assert "resume-note snapshot unavailable" in text


def test_changed_paths_are_computed_once_per_stop(
    git_project, fake_spaces, no_extraction_gate, write_resume, monkeypatch
):
    engine, root, _ = git_project
    calls = []
    real = verify_gate.changed_paths
    monkeypatch.setattr(
        verify_gate, "changed_paths", lambda *a, **k: (calls.append(1), real(*a, **k))[1]
    )
    prompt(engine, root, "codex")
    edit(root)
    write_resume(root)
    stop(engine, root, "codex")
    assert calls == [1]


def test_any_context_map_failure_is_a_type_named_warning(
    git_project, fake_spaces, no_extraction_gate, monkeypatch
):
    engine, root, project = git_project
    monkeypatch.setattr(maintenance, "maintain_context", boom)
    prompt(engine, root, "codex")
    out = stop(engine, root, "codex")
    assert "context map unavailable (RuntimeError)" in out["systemMessage"]
    assert "boom" not in out["systemMessage"]
    assert session_log.last_turn(engine, project, "codex", "s") is not None


def start(engine, root, client, source="startup", session="s", **extra):
    payload = {"hook_event_name": "SessionStart", "session_id": session, "cwd": str(root)}
    payload.update(source=source, **extra)
    return handle_hook(engine, client, payload)


@pytest.fixture
def start_parts(monkeypatch):
    """Stand-ins for P5 retrieval (reset, switch, code graph), P3 profile file and P6 health."""
    calls = {"reset": [], "run": [], "written": [], "profile": []}

    def run(names=None, network=True):
        calls["run"].append(network)
        return ["result"]

    health = types.SimpleNamespace(
        is_stale=lambda hours=24: True,
        run=run,
        write_status=lambda results: calls["written"].append(results),
        failures_for_card=list,
    )
    monkeypatch.setitem(sys.modules, "project_context.health", health)

    def reset_shown(engine, project, client, session, source, parent_session=None):
        calls["reset"].append((client, session, source, parent_session))

    monkeypatch.setattr(retrieval, "reset_shown", reset_shown, raising=False)
    monkeypatch.setattr(retrieval, "context_paused", lambda root: False, raising=False)
    monkeypatch.setattr(retrieval, "code_graph_pointer", lambda root: None, raising=False)
    monkeypatch.setattr(
        knowledge, "write_profile", lambda engine, project: calls["profile"].append(project)
    )
    return calls, health


def unpinned_until_pinned(monkeypatch, fake_spaces):
    """fake_spaces with no pin before SessionStart's pin_space call."""
    space, spaces_stub = fake_spaces
    monkeypatch.setattr(
        spaces_stub,
        "pinned_space",
        lambda engine, project, client, session: space if spaces_stub.pins else None,
    )


@pytest.mark.parametrize("client", CLIENTS)
def test_session_start_pins_resets_checks_health_and_shows_the_card(
    git_project, fake_spaces, start_parts, monkeypatch, client
):
    engine, root, project = git_project
    calls, _ = start_parts
    _, spaces_stub = fake_spaces
    unpinned_until_pinned(monkeypatch, fake_spaces)
    out = start(engine, root, client, parent_session_id="p")
    json.dumps(out)
    context = out["hookSpecificOutput"]
    assert context["hookEventName"] == "SessionStart"
    assert context["additionalContext"].startswith("SESSION CARD (startup) · space personal")
    assert len(context["additionalContext"]) <= continuity.CARD_LIMIT
    assert spaces_stub.pins == [(client, "s")]
    assert calls["reset"] == [(client, "s", "startup", "p")]
    assert calls["profile"] == [project]
    assert calls["run"] == [False] and calls["written"] == [["result"]]


@pytest.mark.parametrize("source", ["startup", "resume", "clear", "compact"])
def test_an_existing_pin_is_never_repinned(git_project, fake_spaces, start_parts, source):
    engine, root, _ = git_project
    _, spaces_stub = fake_spaces
    start(engine, root, "codex", source=source)
    assert spaces_stub.pins == []


@pytest.mark.parametrize("source", ["startup", "resume", "clear", "compact"])
def test_a_pinned_session_keeps_its_space_when_started_elsewhere(
    git_project, start_parts, monkeypatch, source
):
    """Real pin store: a session pinned to a company is not re-pinned from its cwd."""
    engine, root, _ = git_project
    company = spaces.make_space("acme", "company", root.parent / "Acme")
    with monkeypatch.context() as patch:
        patch.setattr(spaces, "space_for_path", lambda path: company)
        spaces.pin_space(engine, None, "codex", "s", str(root))
    start(engine, root, "codex", source=source)
    assert spaces.pinned_space(engine, None, "codex", "s").id == "acme"


def test_a_start_without_a_cwd_pins_nothing_and_writes_no_profile(git_project, start_parts):
    engine, _, project = git_project
    calls, _ = start_parts
    payload = {"hook_event_name": "SessionStart", "session_id": "s", "project_ref": project}
    out = handle_hook(engine, "codex", payload)
    assert spaces.pinned_space(engine, None, "codex", "s") is None
    assert calls["profile"] == []
    assert "session start: space unavailable (PinError)" in out["systemMessage"]
    assert "Blocked" not in out["systemMessage"]


def test_a_busy_pin_store_pins_nothing_and_writes_no_profile(git_project, start_parts, monkeypatch):
    engine, root, _ = git_project
    calls, _ = start_parts
    monkeypatch.setattr(spaces, "PIN_READ_TIMEOUT", 0.05)
    spaces._pins().close()  # create the store and its table
    lock = sqlite3.connect(spaces.state_dir() / "spaces.sqlite", isolation_level=None)
    try:
        lock.execute("BEGIN EXCLUSIVE")
        out = start(engine, root, "codex")
    finally:
        lock.close()
    assert "session start: space unavailable (pin store busy)" in out["systemMessage"]
    assert "spaces.sqlite" not in json.dumps(out)
    assert calls["profile"] == []
    assert spaces.pinned_space(engine, None, "codex", "s") is None


@pytest.mark.parametrize("parent", [["p"], {"id": "p"}, 7, ""])
def test_a_malformed_parent_session_becomes_none(git_project, fake_spaces, start_parts, parent):
    engine, root, _ = git_project
    calls, _ = start_parts
    start(engine, root, "codex", parent_session_id=parent)
    assert calls["reset"][0][3] is None


@pytest.mark.parametrize("source", [None, "", "surprise", ["resume"]])
def test_an_unexpected_source_is_treated_as_startup(git_project, fake_spaces, start_parts, source):
    engine, root, _ = git_project
    calls, _ = start_parts
    out = start(engine, root, "claude-code", source=source)
    assert out["hookSpecificOutput"]["additionalContext"].startswith("SESSION CARD (startup)")
    assert calls["reset"][0][2] == "startup"


def test_fresh_health_is_not_rerun(git_project, fake_spaces, start_parts, monkeypatch):
    engine, root, _ = git_project
    calls, health = start_parts
    monkeypatch.setattr(health, "is_stale", lambda hours=24: False)
    start(engine, root, "codex")
    assert calls["run"] == [] and calls["written"] == []


def test_a_slow_health_check_is_abandoned(git_project, fake_spaces, start_parts, monkeypatch):
    engine, root, _ = git_project
    calls, health = start_parts
    sentinel = object()

    def slow_run(names=None, network=True):
        time.sleep(0.5)
        return sentinel

    monkeypatch.setattr(hooks, "HEALTH_CHECK_SECONDS", 0.05)
    monkeypatch.setattr(health, "run", slow_run)
    began = time.monotonic()
    out = start(engine, root, "codex")
    assert time.monotonic() - began < 0.45  # returned before run finished
    assert sentinel not in calls["written"]  # nothing was written within the bound
    assert "session start: health check unavailable (TimeoutError)" in out["systemMessage"]
    assert out["hookSpecificOutput"]["additionalContext"].startswith("SESSION CARD")
    deadline = time.monotonic() + 5
    while sentinel not in calls["written"] and time.monotonic() < deadline:
        time.sleep(0.05)
    assert calls["written"] == [sentinel]  # the abandoned check did reach write_status later


def test_a_quick_health_check_is_attempted_at_most_hourly(
    git_project, fake_spaces, start_parts, monkeypatch
):
    engine, root, project = git_project
    calls, _ = start_parts
    start(engine, root, "codex", session="one")
    start(engine, root, "codex", session="two")  # is_stale() is still True
    assert calls["run"] == [False]
    with engine.connect(project) as db:
        storage.save_state(
            db, hooks.HEALTH_ATTEMPT_KEY, {"attempted_at": "2000-01-01T00:00:00+00:00"}, "health"
        )
    start(engine, root, "codex", session="three")
    assert calls["run"] == [False, False]


def test_an_unreadable_health_attempt_record_does_not_block_the_check(
    git_project, fake_spaces, start_parts
):
    engine, root, project = git_project
    calls, _ = start_parts
    with engine.connect(project) as db:
        storage.save_state(db, hooks.HEALTH_ATTEMPT_KEY, {"attempted_at": "garbage"}, "health")
    start(engine, root, "codex")
    assert calls["run"] == [False]


def test_missing_optional_parts_are_notices_and_the_card_still_shows(
    git_project, fake_spaces, monkeypatch
):
    engine, root, _ = git_project
    monkeypatch.delattr(retrieval, "reset_shown", raising=False)
    monkeypatch.setitem(sys.modules, "project_context.health", None)
    out = start(engine, root, "codex")
    assert out["hookSpecificOutput"]["additionalContext"].startswith("SESSION CARD")
    assert "session start: context reset unavailable (AttributeError)" in json.dumps(out)


def test_optional_part_without_the_function_is_a_notice(
    git_project, fake_spaces, start_parts, monkeypatch
):
    engine, root, _ = git_project
    monkeypatch.setitem(sys.modules, "project_context.health", types.SimpleNamespace())
    out = start(engine, root, "codex")
    assert out["hookSpecificOutput"]["additionalContext"].startswith("SESSION CARD")
    assert "(AttributeError)" in json.dumps(out)


@pytest.mark.parametrize("step", ["space", "context reset", "profile", "health check"])
def test_each_failing_step_is_visible_and_the_card_still_shows(
    git_project, fake_spaces, start_parts, monkeypatch, step
):
    engine, root, _ = git_project
    calls, health = start_parts
    _, spaces_stub = fake_spaces
    if step == "space":
        monkeypatch.setattr(spaces_stub, "pinned_space", lambda *args: None)
        monkeypatch.setattr(spaces_stub, "pin_space", boom)
    elif step == "context reset":
        monkeypatch.setattr(retrieval, "reset_shown", boom, raising=False)
    elif step == "profile":
        monkeypatch.setattr(knowledge, "write_profile", boom)
    else:
        monkeypatch.setattr(health, "is_stale", boom)
    out = start(engine, root, "claude-code")
    assert f"session start: {step} unavailable (RuntimeError)" in out["systemMessage"]
    assert "boom" not in out["systemMessage"]
    assert out["hookSpecificOutput"]["additionalContext"].startswith("SESSION CARD")
    if step == "space":  # fail closed: no pin, no profile
        assert calls["profile"] == []


def test_card_failure_is_visible(git_project, fake_spaces, start_parts, monkeypatch):
    engine, root, _ = git_project
    monkeypatch.setattr(continuity, "session_card", boom)
    out = start(engine, root, "codex")
    assert "hookSpecificOutput" not in out
    assert "session start: card unavailable (RuntimeError)" in out["systemMessage"]
    assert "boom" not in out["systemMessage"]


def test_capture_warnings_reach_the_session_start_message(
    git_project, fake_spaces, start_parts, monkeypatch
):
    engine, root, _ = git_project
    monkeypatch.setattr(hooks, "_capture", lambda *a, **k: (["capture w1"], False))
    out = start(engine, root, "codex")
    assert "capture w1" in out["systemMessage"]
    assert out["hookSpecificOutput"]["additionalContext"].startswith("SESSION CARD")


def test_compact_start_carries_the_full_note(git_project, fake_spaces, start_parts, write_resume):
    engine, root, _ = git_project
    write_resume(root, goal="compact goal", extra={"Exact commands": "make test"})
    context = start(engine, root, "claude-code", source="compact")["hookSpecificOutput"]
    assert "compact goal" in context["additionalContext"]
    assert "make test" in context["additionalContext"]


@pytest.mark.parametrize("client", CLIENTS)
def test_cli_session_start_prints_valid_json(
    git_project, fake_spaces, start_parts, monkeypatch, capsys, client
):
    engine, root, _ = git_project
    payload = {"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(root)}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert cli.main(["--registry", str(engine.registry_dir), "hook", "--client", client]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"


@pytest.fixture
def two_spaces(tmp_path, monkeypatch):
    """A personal and a company space; place(pin, own) sets the session's pin and the
    project's own space. The real knowledge.write_profile runs."""
    personal = spaces.make_space("personal", "personal", tmp_path / "Work" / "Personal")
    company = spaces.make_space("acme", "company", tmp_path / "Work" / "Acme")
    sealed = spaces.make_space("invalid:walled", "company", tmp_path / "Work" / "Acme")

    def place(pin, own):
        monkeypatch.setattr(spaces, "pinned_space", lambda engine, project, client, session: pin)
        monkeypatch.setattr(spaces, "space_for_path", lambda path: own)

    def seed(space):
        path = knowledge.profile_path(space)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("sentinel\n")
        return path

    return types.SimpleNamespace(
        personal=personal, company=company, sealed=sealed, place=place, seed=seed
    )


@pytest.mark.parametrize("client", CLIENTS)
def test_a_company_session_never_writes_the_personal_profile(git_project, two_spaces, client):
    engine, root, _ = git_project
    two_spaces.place(pin=two_spaces.company, own=two_spaces.personal)
    personal = two_spaces.seed(two_spaces.personal)
    out = start(engine, root, client)
    assert personal.read_text() == "sentinel\n"
    assert not knowledge.profile_path(two_spaces.company).exists()
    assert "session start" not in json.dumps(out)


@pytest.mark.parametrize("client", CLIENTS)
def test_a_personal_session_never_writes_a_company_profile(git_project, two_spaces, client):
    engine, root, _ = git_project
    two_spaces.place(pin=two_spaces.personal, own=two_spaces.company)
    company = two_spaces.seed(two_spaces.company)
    start(engine, root, client)
    assert company.read_text() == "sentinel\n"
    assert not knowledge.profile_path(two_spaces.personal).exists()


def test_a_sealed_session_writes_no_profile(git_project, two_spaces):
    engine, root, _ = git_project
    two_spaces.place(pin=two_spaces.sealed, own=two_spaces.personal)
    start(engine, root, "codex")
    profiles = spaces.state_dir() / "profiles"
    assert not profiles.exists() or list(profiles.iterdir()) == []


@pytest.mark.parametrize("own", ["personal", "company"])
def test_a_session_writes_its_own_space_profile(git_project, two_spaces, own):
    engine, root, _ = git_project
    space = getattr(two_spaces, own)
    two_spaces.place(pin=space, own=space)
    path = two_spaces.seed(space)
    start(engine, root, "codex")
    assert path.read_text() == ""  # rewritten: no confirmed profile facts


# --- Final fix A4: a company session started without its own cabinet is told so -------------

_VARIABLES = {"claude-code": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}


@pytest.mark.parametrize("client", CLIENTS)
def test_company_session_without_its_cabinet_gets_a_notice(
    git_project, two_spaces, start_parts, client
):
    engine, root, _ = git_project
    two_spaces.place(pin=two_spaces.company, own=two_spaces.company)
    out = start(engine, root, client)
    assert "without its own" in out["systemMessage"] and "'acme'" in out["systemMessage"]
    card = out["hookSpecificOutput"]["additionalContext"]
    assert "without its own" in card
    assert "permissionDecision" not in json.dumps(out)  # a notice, never a denial


@pytest.mark.parametrize("client", CLIENTS)
def test_company_session_in_its_cabinet_gets_no_notice(
    git_project, two_spaces, start_parts, monkeypatch, client
):
    engine, root, _ = git_project
    two_spaces.place(pin=two_spaces.company, own=two_spaces.company)
    cabinet = spaces.cabinet_dirs(two_spaces.company)[client]
    cabinet.mkdir(parents=True)
    monkeypatch.setenv(_VARIABLES[client], str(cabinet))
    out = start(engine, root, client)
    assert "without its own" not in json.dumps(out)


@pytest.mark.parametrize("pin", ["personal", "sealed"])
def test_personal_and_sealed_sessions_get_no_cabinet_notice(
    git_project, two_spaces, start_parts, pin
):
    engine, root, _ = git_project
    space = getattr(two_spaces, pin)
    two_spaces.place(pin=space, own=space)
    assert "without its own" not in json.dumps(start(engine, root, "codex"))
