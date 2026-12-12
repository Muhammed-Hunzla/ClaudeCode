"""Code maps in auto mode: session-start checks and the after-commit refresh for Codex."""

import json
import subprocess

import pytest

from project_context.code_graph import AUTO_UPDATE_PROMPT, MIN_CODE_FILES, auto_mode, commit_nudge
from project_context.engine import Engine
from project_context.hooks import handle_hook


def _git(root, *args):
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@example.test", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


def _code(root, count=MIN_CODE_FILES):
    (root / "src").mkdir(parents=True, exist_ok=True)
    for n in range(count):
        (root / "src" / f"m{n}.py").write_text(f"x = {n}\n")


def _repo(tmp_path, count=MIN_CODE_FILES):
    root = tmp_path / "app"
    root.mkdir()
    _code(root, count)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "first")
    return root


def _head(root):
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def _map(root, auto=True, built=None):
    data = root / ".ua"
    data.mkdir(exist_ok=True)
    built = built or _head(root)
    graph = {"version": "1", "project": {"gitCommitHash": built}, "nodes": [], "edges": []}
    (data / "knowledge-graph.json").write_text(json.dumps(graph))
    (data / "meta.json").write_text(json.dumps({"gitCommitHash": built}))
    if auto is not None:
        (data / "config.json").write_text(json.dumps({"autoUpdate": auto}))


# ---------------------------------------------------------------- session start


def test_folders_without_enough_code_get_no_notice(tmp_path):
    root = _repo(tmp_path, count=MIN_CODE_FILES - 1)
    assert auto_mode(root, "codex") is None


def test_code_without_git_asks_before_git_init(tmp_path):
    root = tmp_path / "plain"
    _code(root)
    text = auto_mode(root, "claude-code")
    assert "not a git repository" in text and "git init" in text and "ask" in text.lower()


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_first_visit_builds_the_map_in_auto_mode(tmp_path, client):
    root = _repo(tmp_path)
    assert "/understand --auto-update" in auto_mode(root, client)


@pytest.mark.parametrize("auto", [False, None])
def test_existing_map_without_auto_mode_is_switched_on(tmp_path, auto):
    root = _repo(tmp_path)
    _map(root, auto=auto)
    assert "--auto-update" in auto_mode(root, "codex")


def test_current_map_in_auto_mode_needs_nothing(tmp_path):
    root = _repo(tmp_path)
    _map(root)
    assert auto_mode(root, "codex") is None
    assert auto_mode(root, "claude-code") is None


def test_stale_map_is_refreshed_by_codex_and_left_to_the_plugin_in_claude(tmp_path):
    root = _repo(tmp_path)
    _map(root, built="0" * 40)
    assert AUTO_UPDATE_PROMPT in auto_mode(root, "codex")
    assert auto_mode(root, "claude-code") is None


def test_legacy_data_folder_is_honoured(tmp_path):
    root = _repo(tmp_path)
    _map(root)
    (root / ".ua").rename(root / ".understand-anything")
    assert auto_mode(root, "codex") is None


# ---------------------------------------------------------------- after a commit


@pytest.mark.parametrize(
    "command", ["git commit -m 'x'", "git merge main", "git cherry-pick abc", "git rebase main"]
)
def test_codex_commit_triggers_a_refresh(tmp_path, command):
    root = _repo(tmp_path)
    _map(root)
    assert AUTO_UPDATE_PROMPT in commit_nudge(root, "codex", command)


@pytest.mark.parametrize(
    "client, command, auto",
    [
        ("codex", "git status", True),
        ("claude-code", "git commit -m x", True),
        ("codex", "git commit -m x", False),
    ],
)
def test_no_refresh_otherwise(tmp_path, client, command, auto):
    root = _repo(tmp_path)
    _map(root, auto=auto)
    assert commit_nudge(root, client, command) is None


def test_no_refresh_without_a_map(tmp_path):
    root = _repo(tmp_path)
    assert commit_nudge(root, "codex", "git commit -m x") is None


# ---------------------------------------------------------------- through the hooks


def test_codex_post_commit_hook_returns_the_refresh(tmp_path):
    root = _repo(tmp_path)
    _map(root)
    engine = Engine(tmp_path / "registry")
    engine.register(root)
    out = handle_hook(
        engine,
        "codex",
        {
            "hook_event_name": "PostToolUse",
            "session_id": "s",
            "cwd": str(root),
            "tool_name": "shell",
            "tool_input": {"command": "git commit -m 'feature'"},
            "tool_response": "ok",
        },
    )
    assert AUTO_UPDATE_PROMPT in out["hookSpecificOutput"]["additionalContext"]


def test_session_card_carries_the_auto_mode_line(tmp_path):
    root = _repo(tmp_path)
    engine = Engine(tmp_path / "registry")
    engine.register(root)
    payload = {"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(root)}
    out = handle_hook(engine, "codex", dict(payload, source="startup"))
    assert "/understand --auto-update" in out["hookSpecificOutput"]["additionalContext"]
