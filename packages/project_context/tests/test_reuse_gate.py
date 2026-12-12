import json
import tempfile

import pytest

from project_context import cli
from project_context.engine import Engine
from project_context.hooks import handle_hook
from project_context.reuse_gate import (
    _may_write,
    check_reuse_preflight,
    record_preflight,
    subagent_id,
)

TEMP = tempfile.gettempdir()


def _bash(command: str) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": command}}


@pytest.mark.parametrize(
    "command",
    [
        "uv run --with pytest python -m pytest -q tests 2>&1 | tail -20",
        "python3 -m mypy src",
        "python -m unittest discover -s tests",
        "uv run pytest -q > /dev/null 2>&1",
        "pytest -q > /tmp/out.log 2>&1",
        f"uv run pytest -q >> {TEMP}/claude/run.log",
        'project-context reuse-preflight id \'{"note": "python -> x > y"}\' | head -c 400',
        'project-context reuse-preflight id \'{"inspected": "source in bash > x"}\'',
        'grep -n "a > b" src/app.py',
        "sed -n 's/x/<y>/p' src/app.py",
        "echo 'python and node are words here' | wc -l",
    ],
)
def test_verification_commands_are_not_writes(command):
    assert not _may_write(_bash(command))


@pytest.mark.parametrize(
    "tool", ["Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch", "write_file"]
)
def test_every_file_writing_tool_needs_a_receipt(tool):
    from project_context import tool_guard

    assert tool.lower() in tool_guard.WRITE_TOOLS
    assert _may_write({"tool_name": tool, "tool_input": {}})


def test_unsafe_workspace_uses_the_shared_scratch_roots(tmp_path):
    from pathlib import Path

    from project_context import shell_words
    from project_context.hooks import _unsafe_workspace

    for root in shell_words.SCRATCH_ROOTS:
        assert _unsafe_workspace(Path(root) / "some-project")
    assert not _unsafe_workspace(Path("/Users/someone/code/app"))


@pytest.mark.parametrize(
    "command",
    [
        'python -c \'open("a.py","w").write("x")\'',
        "python scripts/generate.py",
        "python -m pip install requests",
        "python -m pytest -q; python -c 'print(1)'",
        "python -m pytest > src/out.txt",
        "echo x > src/app.js",
        "pytest > /tmp/../Users/someone/project/file.py",
        "node build.js",
        "sed -i s/a/b/ src/app.js",
        "cat a | tee b",
        "cp a b",
        "bash -c 'echo x > src/a.py'",
        'sh -c "python gen.py"',
        'eval "echo x > src/a.py"',
        'echo "$(rm -rf build)"',
        'echo "`touch src/a.py`"',
        'echo "x" > src/a.py',
        "python -c 'print(1)'",
    ],
)
def test_write_capable_commands_still_need_receipt(command):
    assert _may_write(_bash(command))


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_current_project_session_turn_receipt_required(tmp_path, client):
    root = tmp_path / "project"
    root.mkdir()
    (root / "page.js").write_text("export const value = 1;")
    engine = Engine(tmp_path / "registry")
    project = engine.register(root)["project_id"]
    engine.prepare_prompt(project, client, "s", "t1", "1", "Add a second page.")
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": "s",
        "project_ref": project,
        "tool_name": "Write",
        "tool_input": {"file_path": str(root / "page.js")},
    }
    assert (
        handle_hook(engine, client, payload)["hookSpecificOutput"]["permissionDecision"] == "deny"
    )
    receipt = record_preflight(
        engine,
        project,
        client,
        "s",
        "Shared dashboard rendering",
        ["dashboard.js"],
        ["page.js", "second.js"],
        "Only channel data and scoped styles vary",
        ["page.js"],
    )
    assert receipt["receipt_id"]
    assert handle_hook(engine, client, payload) == {}
    assert (
        handle_hook(engine, client, dict(payload, session_id="other"))["hookSpecificOutput"][
            "permissionDecision"
        ]
        == "deny"
    )
    engine.prepare_prompt(project, client, "s", "t2", "1", "Add a third page.")
    assert (
        handle_hook(engine, client, payload)["hookSpecificOutput"]["permissionDecision"] == "deny"
    )
    with pytest.raises(ValueError, match="inside this project"):
        record_preflight(
            engine,
            project,
            client,
            "s",
            "Shared rendering",
            ["x"],
            ["y"],
            "Only data varies",
            ["../elsewhere.js"],
        )


def test_reads_and_bookkeeping_are_not_blocked():
    assert check_reuse_preflight(None, {"tool_name": "Read"}, "claude-code") == {}
    assert (
        check_reuse_preflight(
            None, {"tool_name": "Bash", "tool_input": {"command": "cat src/app.js"}}, "claude-code"
        )
        == {}
    )
    assert (
        check_reuse_preflight(
            None,
            {
                "tool_name": "Bash",
                "tool_input": {"command": "project-context reuse-preflight id '{}'"},
            },
            "claude-code",
        )
        == {}
    )


def test_empty_new_project_can_record_preflight(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    engine = Engine(tmp_path / "registry")
    project = engine.register(root)["project_id"]
    engine.prepare_prompt(project, "codex", "s", "t1", "1", "Build a new app.")
    kwargs = {
        "client": "codex",
        "session_id": "s",
        "responsibilities": "New app skeleton",
        "shared_units": ["src/app.js"],
        "consumers": ["index.html"],
        "differences": "Single initial consumer",
        "inspected_paths": [],
    }
    with pytest.raises(ValueError, match="require inspected"):
        record_preflight(engine, project, **kwargs)
    assert record_preflight(engine, project, **kwargs, new_project=True)["receipt_id"]
    (root / "existing.js").write_text("export const x=1;")
    with pytest.raises(ValueError, match="require inspected"):
        record_preflight(engine, project, **kwargs, new_project=True)


MAP = {
    "responsibilities": "Shared dashboard rendering",
    "shared_units": ["dashboard.js"],
    "consumers": ["page.js"],
    "differences": "Only channel data and scoped styles vary",
    "inspected_paths": ["page.js"],
}


def _delegating_project(tmp_path, client="claude-code"):
    root = tmp_path / "project"
    root.mkdir()
    (root / "page.js").write_text("export const value = 1;")
    engine = Engine(tmp_path / "registry")
    project = engine.register(root)["project_id"]
    engine.prepare_prompt(project, client, "s", "t1", "1", "Delegate the page work.")
    return root, engine, project


def _write_call(root, project, **extra):
    return {
        "hook_event_name": "PreToolUse",
        "session_id": "s",
        "project_ref": project,
        "tool_name": "Write",
        "tool_input": {"file_path": str(root / "page.js")},
        **extra,
    }


def _decision(engine, payload, client="claude-code"):
    output = handle_hook(engine, client, payload)
    return output.get("hookSpecificOutput", {}).get("permissionDecision", "allow")


def test_subagent_receipt_survives_parent_turns(tmp_path):
    root, engine, project = _delegating_project(tmp_path)
    call = _write_call(root, project, agent_id="a1b2c3d4", agent_type="general-purpose")
    # The observed failure: a session receipt is tied to turn t1, then the parent moves on
    # (a new prompt or another subagent's hand-back) while this subagent is still working.
    record_preflight(engine, project, "claude-code", "s", **MAP)
    engine.prepare_prompt(project, "claude-code", "s", "t2", "1", "Another agent handed back.")
    denied = handle_hook(engine, "claude-code", call)["hookSpecificOutput"]
    assert denied["permissionDecision"] == "deny"
    assert '"agent_id": "a1b2c3d4"' in denied["permissionDecisionReason"]
    record_preflight(engine, project, "claude-code", "s", agent_id="a1b2c3d4", **MAP)
    assert handle_hook(engine, "claude-code", call) == {}
    engine.prepare_prompt(project, "claude-code", "s", "t3", "1", "The parent keeps working.")
    assert handle_hook(engine, "claude-code", call) == {}


def test_subagent_receipt_is_scoped_to_that_subagent(tmp_path):
    root, engine, project = _delegating_project(tmp_path)
    record_preflight(engine, project, "claude-code", "s", agent_id="agent-one", **MAP)
    assert _decision(engine, _write_call(root, project, agent_id="agent-one")) == "allow"
    assert _decision(engine, _write_call(root, project, agent_id="agent-two")) == "deny"
    # The parent agent needs its own receipt.
    assert _decision(engine, _write_call(root, project)) == "deny"


def test_parallel_subagents_do_not_overwrite_each_other(tmp_path):
    root, engine, project = _delegating_project(tmp_path)
    record_preflight(engine, project, "claude-code", "s", agent_id="agent-one", **MAP)
    record_preflight(engine, project, "claude-code", "s", agent_id="agent-two", **MAP)
    assert _decision(engine, _write_call(root, project, agent_id="agent-one")) == "allow"
    assert _decision(engine, _write_call(root, project, agent_id="agent-two")) == "allow"


def test_current_turn_session_receipt_still_covers_subagents(tmp_path):
    root, engine, project = _delegating_project(tmp_path)
    record_preflight(engine, project, "claude-code", "s", **MAP)
    assert _decision(engine, _write_call(root, project, agent_id="agent-one")) == "allow"


def test_codex_subagents_keep_the_parent_turn_binding(tmp_path):
    root, engine, project = _delegating_project(tmp_path, client="codex")
    record_preflight(engine, project, "codex", "s", **MAP)
    assert _decision(engine, _write_call(root, project), "codex") == "allow"
    engine.prepare_prompt(project, "codex", "s", "t2", "1", "Next prompt.")
    assert _decision(engine, _write_call(root, project), "codex") == "deny"


@pytest.mark.parametrize("bad", ["", "../x", "a b", "x" * 129, 7])
def test_malformed_agent_ids_are_rejected(tmp_path, bad):
    _root, engine, project = _delegating_project(tmp_path)
    with pytest.raises(ValueError, match="agent_id"):
        record_preflight(engine, project, "claude-code", "s", agent_id=bad, **MAP)
    assert subagent_id({"agent_id": bad}) is None


def test_malformed_payload_agent_id_is_treated_as_the_parent(tmp_path):
    root, engine, project = _delegating_project(tmp_path)
    record_preflight(engine, project, "claude-code", "s", **MAP)
    engine.prepare_prompt(project, "claude-code", "s", "t2", "1", "Next prompt.")
    reason = handle_hook(engine, "claude-code", _write_call(root, project, agent_id="a b"))[
        "hookSpecificOutput"
    ]["permissionDecisionReason"]
    assert "agent_id" not in reason


def test_cli_records_a_subagent_receipt(tmp_path, capsys):
    _root, _engine, project = _delegating_project(tmp_path)
    value = json.dumps(dict(MAP, client="claude-code", session_id="s", agent_id="agent-one"))
    common = ["--registry", str(tmp_path / "registry")]
    assert cli.main(common + ["reuse-preflight", project, value]) == 0
    assert json.loads(capsys.readouterr().out)["agent_id"] == "agent-one"


def _write(cwd, file_path, session="chat"):
    return {
        "hook_event_name": "PreToolUse",
        "session_id": session,
        "cwd": str(cwd),
        "tool_name": "Write",
        "tool_input": {"file_path": str(file_path)},
    }


def _verdict(result):
    return result.get("hookSpecificOutput", {}).get("permissionDecision")


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_projectless_chat_can_write(tmp_path, client):
    chat = tmp_path / "Codex" / "2026-12-12" / "can"
    chat.mkdir(parents=True)
    engine = Engine(tmp_path / "registry")
    (tmp_path / "registered").mkdir()
    engine.register(tmp_path / "registered")
    assert handle_hook(engine, client, _write(chat, chat / "notes.md")) == {}
    shell = dict(
        _write(chat, chat / "x"), tool_name="Bash", tool_input={"command": "echo hi > a.txt"}
    )
    assert handle_hook(engine, client, shell) == {}


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_projectless_chat_keeps_the_delete_and_secret_guards(tmp_path, client):
    chat = tmp_path / "chat"
    chat.mkdir()
    engine = Engine(tmp_path / "registry")
    delete = dict(_write(chat, chat / "x"), tool_name="Bash", tool_input={"command": "rm -rf src"})
    assert _verdict(handle_hook(engine, client, delete)) == "deny"
    fake = "sk_live_" + "51GuardTestAbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    secret = dict(
        _write(chat, chat / "k.txt"),
        tool_input={"file_path": str(chat / "k.txt"), "content": "KEY=" + fake},
    )
    assert _verdict(handle_hook(engine, client, secret)) == "deny"


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_write_into_a_registered_project_from_elsewhere_needs_a_receipt(tmp_path, client):
    chat = tmp_path / "chat"
    chat.mkdir()
    root = tmp_path / "project"
    root.mkdir()
    engine = Engine(tmp_path / "registry")
    project = engine.register(root)["project_id"]
    result = handle_hook(engine, client, _write(chat, root / "page.js"))
    assert _verdict(result) == "deny"
    reason = result["hookSpecificOutput"]["permissionDecisionReason"]
    assert project in reason and "PROJECT_UUID" not in reason


def test_ambiguous_write_names_the_candidate_projects(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    engine = Engine(tmp_path / "registry")
    a = engine.register(first)["project_id"]
    b = engine.register(second)["project_id"]
    result = handle_hook(engine, "codex", _write(first, second / "page.js"))
    assert _verdict(result) == "deny"
    reason = result["hookSpecificOutput"]["permissionDecisionReason"]
    assert a in reason and b in reason and "PROJECT_UUID" not in reason
