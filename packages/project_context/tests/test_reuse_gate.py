import tempfile

import pytest

from project_context.engine import Engine
from project_context.hooks import handle_hook
from project_context.reuse_gate import _may_write, check_reuse_preflight, record_preflight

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
