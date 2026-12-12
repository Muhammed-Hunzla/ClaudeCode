import io
import json
import subprocess

import pytest

from project_context import cli
from project_context.engine import Engine
from project_context.hooks import handle_hook

AWS = "AKIA" + "Q7ZK3MNB8YVHT2LP"


@pytest.mark.usefixtures("project_cwd")
@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_guards_run_in_unregistered_folders(tmp_path, client):
    engine = Engine(tmp_path / "registry")
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": "s",
        "cwd": str(tmp_path),
        "tool_name": "Bash",
        "tool_input": {"command": "rm -rf src"},
    }
    out = handle_hook(engine, client, payload)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "_to_delete" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_guard_errors_fail_closed(tmp_path, monkeypatch):
    from project_context import secret_guard

    def broken(_payload):
        raise RuntimeError("boom")

    monkeypatch.setattr(secret_guard, "check_tool_call", broken)
    out = handle_hook(
        Engine(tmp_path / "r"),
        "claude-code",
        {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {}},
    )
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "unavailable" in out["hookSpecificOutput"]["permissionDecisionReason"]


def _run_cli_with_broken_engine(monkeypatch, capsys, tmp_path, payload):
    def broken_engine(*_args, **_kwargs):
        raise OSError("registry unavailable")

    monkeypatch.setattr(cli, "Engine", broken_engine)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert cli.main(["--registry", str(tmp_path), "hook", "--client", "codex"]) == 0
    return json.loads(capsys.readouterr().out)


def test_cli_engine_failure_still_denies_secrets(monkeypatch, capsys, tmp_path):
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": "a.py", "content": f"k='{AWS}'"},
    }
    out = _run_cli_with_broken_engine(monkeypatch, capsys, tmp_path, payload)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_cli_engine_failure_allows_safe_calls_with_warning(monkeypatch, capsys, tmp_path):
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Read", "tool_input": {}}
    out = _run_cli_with_broken_engine(monkeypatch, capsys, tmp_path, payload)
    assert "unavailable" in out["systemMessage"]


def _git_project(tmp_path):
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    for args in (["add", "."], ["commit", "-qm", "init"]):
        subprocess.run(
            ["git", "-C", str(root), "-c", "user.email=t@e.st", "-c", "user.name=t", *args],
            check=True,
        )
    engine = Engine(tmp_path / "registry")
    return engine, root, engine.register(root)["project_id"]


def test_stop_blocks_on_failed_check_before_extraction_gate(tmp_path):
    from project_context import verify_gate

    engine, root, project = _git_project(tmp_path)
    verify_gate.command_config(engine, project, "false", None, False)
    base = {"session_id": "s", "cwd": str(root)}
    handle_hook(
        engine, "claude-code", dict(base, hook_event_name="UserPromptSubmit", prompt="edit a")
    )
    (root / "src" / "a.py").write_text("x = 2\n")
    out = handle_hook(
        engine,
        "claude-code",
        dict(base, hook_event_name="Stop", last_assistant_message="done"),
    )
    assert out["decision"] == "block"
    assert "Verification failed" in out["reason"]


def test_verify_stop_crash_is_visible_and_never_blocks(tmp_path, monkeypatch):
    from project_context import verify_gate

    engine, root, _ = _git_project(tmp_path)

    def boom(*_args, **_kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(verify_gate, "check_stop", boom)
    out = handle_hook(
        engine,
        "claude-code",
        {"hook_event_name": "Stop", "session_id": "s", "cwd": str(root)},
    )
    assert out.get("decision") != "block"
    assert "verification unavailable: RuntimeError" in out["systemMessage"]


def test_corrupt_snapshot_is_a_warning_and_is_cleared(tmp_path):
    from project_context import verify_gate

    engine, root, project = _git_project(tmp_path)
    with engine.connect(project) as db:
        db.execute(
            "INSERT INTO sync_state(source_id,cursor,status) VALUES(?,?,'snapshot')",
            (verify_gate._key("claude-code", "s"), json.dumps(["not", "a", "dict"])),
        )
    out = handle_hook(
        engine,
        "claude-code",
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "s",
            "cwd": str(root),
            "prompt": "hi",
        },
    )
    assert "verification snapshot unavailable" in json.dumps(out)
    assert verify_gate._load(engine, project, "claude-code", "s") is None


def test_snapshot_failure_is_a_warning_not_a_crash(tmp_path, monkeypatch):
    from project_context import verify_gate

    engine, root, _ = _git_project(tmp_path)

    def boom(*_args, **_kwargs):
        raise OSError("disk")

    monkeypatch.setattr(verify_gate, "begin_turn", boom)
    out = handle_hook(
        engine,
        "claude-code",
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": "s",
            "cwd": str(root),
            "prompt": "hi",
        },
    )
    assert "verification snapshot unavailable" in json.dumps(out)


# --- Oversized shell commands are denied before any guard parses them (Task 15 fix round 2) ---


def _shell_payloads(command):
    return [
        {"tool_name": "Bash", "tool_input": {"command": command}},
        {"tool_name": "exec_command", "tool_input": {"cmd": command}},
        {"tool_name": "exec_command", "tool_input": {"command": ["bash", "-lc", command]}},
    ]


def _denial(payload):
    from project_context import tool_guard

    out = tool_guard.check({"hook_event_name": "PreToolUse", "cwd": "/", **payload})
    return out["hookSpecificOutput"]["permissionDecisionReason"] if out else None


@pytest.mark.parametrize("payload", _shell_payloads("ls " + "a" * (300 * 1024)))
def test_shell_commands_over_the_cap_are_denied(payload):
    reason = _denial(payload)
    assert reason is not None and "too long" in reason and "could not be checked" in reason


@pytest.mark.parametrize("payload", _shell_payloads("ls " + "a b " * (60 * 1024)))
def test_shell_commands_under_the_cap_are_still_checked(payload):
    import time

    start = time.perf_counter()
    assert _denial(payload) is None  # 240 KiB of plain words: allowed as before
    # Every guard stays linear in the word count. The bash -lc form also tokenises the whole
    # script as one quoted 240 KiB word, which shlex itself takes about 1 s for (it did before
    # the forget rule too: a known superlinear cost, hence the size cap), so it gets 3 s.
    limit = 3.0 if isinstance(payload["tool_input"].get("command"), list) else 1.0
    assert time.perf_counter() - start < limit


def test_a_2mb_command_is_denied_in_under_a_second():
    import time

    start = time.perf_counter()
    reason = _denial({"tool_name": "Bash", "tool_input": {"command": "ls " + "a" * 2_000_000}})
    assert reason is not None and "too long" in reason
    assert time.perf_counter() - start < 1.0


def test_large_file_contents_are_not_capped():
    # Write/Edit/apply_patch content stays uncapped without walls (secret_guard is linear).
    content = "x = 1\n" * (2 * 1024 * 1024 // 6)
    payload = {"tool_name": "Write", "tool_input": {"file_path": "/tmp/a.py", "content": content}}
    assert _denial(payload) is None
