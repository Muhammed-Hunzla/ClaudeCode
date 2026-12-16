import io
import json
import os
import sqlite3
from pathlib import Path

import pytest

from project_context import (
    cli,
    health,
    mcp_server,
    retrieval,
    space_layout,
    spaces,
    tool_guard,
    wall_guard,
)
from project_context.engine import Engine
from project_context.hooks import handle_hook


def _reason(out):
    return out["hookSpecificOutput"]["permissionDecisionReason"]


def _session(work_spaces, tmp_path, client, cwd):
    engine = Engine(tmp_path / "registry")
    project = engine.register(work_spaces.acme / "repo")["project_id"]
    engine.bind_session(client, "s", project)
    spaces.pin_space(engine, project, client, "s", str(cwd))
    return engine


def _payload(tool, cwd, session="s", **args):
    payload = {
        "hook_event_name": "PreToolUse",
        "cwd": str(cwd),
        "tool_name": tool,
        "tool_input": args,
    }
    if session is not None:
        payload["session_id"] = session
    return payload


def _call(engine, client, tool, cwd, **args):
    return handle_hook(engine, client, _payload(tool, cwd, **args))


def _guard(client, tool, cwd, session="s", **args):
    """tool_guard.check alone (no reuse gate): None allows the call."""
    return tool_guard.check(_payload(tool, cwd, session, **args), None, client)


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_company_session_walls_in_both_clients(work_spaces, tmp_path, client):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, client, repo)
    assert _call(engine, client, "Read", repo, file_path=str(repo / "a.py")) == {}
    grep = _call(engine, client, "Grep", repo, pattern="x", path=str(work_spaces.beta))
    assert "'beta'" in _reason(grep)
    notes = work_spaces.personal / "notes/x.md"
    patch = f"*** Begin Patch\n*** Add File: {notes}\n+x\n*** End Patch\n"
    # Codex shape: the patch text arrives in tool_input.command.
    assert "'personal'" in _reason(_call(engine, client, "apply_patch", repo, command=patch))
    drift = _reason(_call(engine, client, "Read", work_spaces.beta / "repo", file_path="a.py"))
    assert "'acme'" in drift and "'beta'" in drift


def test_wall_runs_before_the_reuse_gate_and_names_the_space(work_spaces, tmp_path):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, "codex", repo)
    out = _call(
        engine, "codex", "Write", repo, file_path=str(work_spaces.beta / "repo/a.py"), content="x"
    )
    reason = _reason(out)
    assert "space wall" in reason and "'beta'" in reason
    assert "receipt" not in reason  # the reuse gate never ran


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_personal_session_cannot_enter_a_company(work_spaces, tmp_path, client):
    docs = work_spaces.home / "Documents"
    engine = _session(work_spaces, tmp_path, client, docs)
    target = str(work_spaces.acme / "repo/a.py")
    assert "'acme'" in _reason(_call(engine, client, "Read", docs, file_path=target))
    moved = _reason(_call(engine, client, "Bash", work_spaces.acme / "repo", command="ls"))
    assert "'personal'" in moved and "'acme'" in moved


def test_guard_order_is_secret_then_command_then_wall(work_spaces):
    repo = work_spaces.acme / "repo"
    spaces.pin_space(None, None, "codex", "s", str(repo))
    secret = "sk-" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"
    foreign = str(work_spaces.beta / "repo/a.py")
    out = _guard("codex", "Write", repo, file_path=foreign, content=f'KEY = "{secret}"')
    assert "space wall" not in _reason(out)
    rm = _reason(_guard("codex", "Bash", repo, command=f"rm -rf {work_spaces.beta}"))
    assert "space wall" not in rm


# --- Missing pins: pin the working directory's space on first use (user decision 2026-12-10)


def test_unpinned_sessions_pin_the_working_directory_on_first_use(work_spaces, tmp_path):
    payload = _payload(
        "Read", work_spaces.beta / "repo", "new", file_path=str(work_spaces.acme / "repo/a.py")
    )
    assert "'acme'" in _reason(handle_hook(Engine(tmp_path / "registry"), "codex", payload))
    assert spaces.pinned_space(None, None, "codex", "new").id == "beta"
    # The pin holds: moving to Acme later is drift, not a new space.
    drift = _guard("codex", "Read", work_spaces.acme / "repo", "new", file_path="a.py")
    assert "'beta'" in _reason(drift) and "'acme'" in _reason(drift)


def test_first_use_pin_follows_claude_project_dir(work_spaces, monkeypatch):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(work_spaces.acme / "repo"))
    out = _guard("claude-code", "Read", work_spaces.acme / "repo", "c1", file_path="a.py")
    assert out is None
    assert spaces.pinned_space(None, None, "claude-code", "c1").id == "acme"


def test_first_use_pin_failure_denies(work_spaces, monkeypatch):
    def broken(*_args):
        raise OSError("read-only state store")

    monkeypatch.setattr(spaces, "pin_space", broken)
    out = _guard("codex", "Read", work_spaces.acme / "repo", "p1", file_path="a.py")
    reason = _reason(out)
    assert "space wall" in reason and "could not be recorded" in reason


def test_pin_lookup_failure_denies_instead_of_using_the_working_directory(
    work_spaces, tmp_path, monkeypatch
):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, "codex", repo)

    def broken(*_args):
        raise RuntimeError("locked")

    monkeypatch.setattr(spaces, "pinned_space", broken)
    reason = _reason(_call(engine, "codex", "Read", repo, file_path=str(repo / "a.py")))
    assert "could not be recorded" in reason


def test_corrupt_pin_is_sealed_and_never_falls_back(work_spaces):
    repo = work_spaces.acme / "repo"
    spaces.pin_space(None, None, "codex", "s", str(repo))
    with spaces._pins() as db:
        db.execute("UPDATE pins SET record='not json'")
    db.close()
    reason = _reason(_guard("codex", "Read", repo, file_path=str(repo / "a.py")))
    assert "invalid:pin-corrupt" in reason
    assert spaces.pinned_space(None, None, "codex", "s").id == "invalid:pin-corrupt"


def test_no_working_directory_and_no_pin_denies_without_pinning(work_spaces):
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": "nocwd",
        "tool_name": "Read",
        "tool_input": {"file_path": str(work_spaces.acme / "repo/a.py")},
    }
    assert "space wall" in _reason(tool_guard.check(payload, None, "codex"))
    assert spaces.pinned_space(None, None, "codex", "nocwd") is None


# --- Session ids -----------------------------------------------------------------------------


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_missing_session_id_denies_when_walls_exist(work_spaces, client):
    out = _guard(client, "Read", work_spaces.acme / "repo", None, file_path="a.py")
    assert "session id" in _reason(out)


def test_codex_thread_id_names_the_session(work_spaces):
    payload = _payload("Read", work_spaces.acme / "repo", None, file_path="a.py")
    payload["thread_id"] = "t1"
    assert tool_guard.check(payload, None, "codex") is None
    assert spaces.pinned_space(None, None, "codex", "t1").id == "acme"


def test_missing_client_denies_when_walls_exist(work_spaces):
    payload = _payload("Read", work_spaces.acme / "repo", file_path="a.py")
    assert "space wall" in _reason(tool_guard.check(payload))


# --- The state store is locked while walls exist (user decision 2026-12-10) ------------------


def _state():
    return spaces.state_dir()


def _db():
    return str(_state() / "spaces.sqlite")


@pytest.fixture(params=["acme", "personal"])
def any_session(request, work_spaces):
    """A pinned company or personal session; returns its working directory."""
    cwd = work_spaces.acme / "repo" if request.param == "acme" else work_spaces.home / "Documents"
    spaces.pin_space(None, None, "codex", "s", str(cwd))
    return cwd


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("Write", lambda: {"file_path": _db(), "content": "x"}),
        ("Edit", lambda: {"file_path": _db(), "old_string": "a", "new_string": "b"}),
        ("MultiEdit", lambda: {"file_path": str(_state() / "config.toml"), "edits": []}),
        ("NotebookEdit", lambda: {"notebook_path": str(_state() / "n.ipynb"), "new_source": ""}),
        ("mcp__filesystem__write_file", lambda: {"path": _db(), "content": "x"}),
        ("mcp__sqlite__execute", lambda: {"db_path": _db(), "sql": "DELETE FROM pins"}),
    ],
)
def test_state_store_tools_cannot_write(any_session, tool, args):
    reason = _reason(_guard("codex", tool, any_session, **args()))
    assert "state store" in reason


def test_state_store_apply_patch_cannot_write(any_session):
    patch = (
        f"*** Begin Patch\n*** Update File: {_state() / 'config.toml'}\n@@\n-a\n+b\n*** End Patch\n"
    )
    assert "state store" in _reason(_guard("codex", "apply_patch", any_session, command=patch))


@pytest.mark.parametrize(
    "command",
    [
        "sqlite3 ~/.project-context/spaces.sqlite 'DELETE FROM pins'",
        "rm ~/.project-context/spaces.sqlite",
        "mv ~/.project-context/spaces.sqlite {scratch}/x",
        "cp {scratch}/x ~/.project-context/spaces.sqlite",
        "echo x > ~/.project-context/config.toml",
        "python3 -c 'print(1)' >> ~/.project-context/config.toml",
        "touch ~/.project-context/context-off",
        "ln -sf {scratch}/x ~/.project-context/spaces.sqlite",
    ],
)
def test_state_store_shell_cannot_write(any_session, work_spaces, command):
    _state()
    text = command.format(scratch=work_spaces.scratch)
    reason = _reason(_guard("codex", "Bash", any_session, command=text))
    assert "state store" in reason


@pytest.mark.parametrize(
    "command",
    [
        "cd ~/.project-context && sqlite3 spaces.sqlite",
        "cd ~/.project-context && cp {scratch}/x spaces.sqlite",
        "cd ~/.project-context; python3 w.py",
    ],
)
def test_state_store_cannot_be_written_after_a_cd(any_session, work_spaces, command):
    _state()
    text = command.format(scratch=work_spaces.scratch)
    reason = _reason(_guard("codex", "Bash", any_session, command=text))
    # A company session may not even read there (OUTSIDE); a personal one hits the lock.
    assert "state store" in reason or "outside company space" in reason


def test_bare_write_destinations_after_a_cd_count_as_writes(work_spaces):
    repo = work_spaces.acme / "repo"
    spaces.pin_space(None, None, "codex", "s", str(repo))
    (work_spaces.home / ".claude/rules").mkdir(parents=True)
    copy = f"cd ~/.claude/rules && cp {repo}/a git.md"
    assert "outside company space 'acme'" in _reason(_guard("codex", "Bash", repo, command=copy))
    assert _guard("codex", "Bash", repo, command="cd ~/.claude/rules && cat git.md") is None


def test_shell_working_in_the_state_store_is_locked(work_spaces):
    docs = work_spaces.home / "Documents"
    spaces.pin_space(None, None, "codex", "s", str(docs))
    # The shell's own folder is the store (Codex workdir): any program may write there.
    reason = _reason(
        _guard("codex", "Bash", docs, command="sqlite3 spaces.sqlite", workdir=str(_state()))
    )
    assert "state store" in reason


def test_state_store_through_a_symlink_cannot_write(any_session, work_spaces):
    link = work_spaces.scratch / "store"
    os.symlink(_state(), link)
    reason = _reason(_guard("codex", "Bash", any_session, command=f"rm {link}/spaces.sqlite"))
    assert "state store" in reason


def test_personal_sessions_may_still_read_the_state_store(work_spaces):
    docs = work_spaces.home / "Documents"
    spaces.pin_space(None, None, "codex", "s", str(docs))
    assert _guard("codex", "Read", docs, file_path=str(_state() / "config.toml")) is None
    assert _guard("codex", "Bash", docs, command="cat ~/.project-context/config.toml") is None


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_project_context_cli_still_runs_from_any_session(work_spaces, any_session, client):
    spaces.pin_space(None, None, client, "s", str(any_session))
    receipt = json.dumps(
        {
            "client": client,
            "session_id": "s",
            "responsibilities": "x",
            "inspected_paths": [str(any_session / "a.py")],
        }
    )
    command = f"project-context reuse-preflight 9925d7c9 '{receipt}'"
    assert _guard(client, "Bash", any_session, command=command) is None
    assert _guard(client, "Bash", any_session, command="project-context doctor") is None


# --- Globs: a glob's matches are written like the glob itself (fix round 1, C1) ---------------

GLOB_WRITES = [
    "rm -f ~/.project-c*/spaces.sqlite",
    "rm -f ~/.project-contex?/spaces.sqlite",
    "rm -f ~/.[p]roject-context/spaces.sqlite",
    "cp /dev/null ~/.project-c*/spaces.sqlite",
    "sed -i '' 's#Work#Nowhere#' ~/.project-c*/config.toml",
    "mv ~/.project-c* ~/Documents/old",
    "echo x > ~/.project-c*/config.toml",
    "python3 w.py ~/.project-c*/config.toml",
]


@pytest.mark.parametrize("command", GLOB_WRITES)
def test_globs_cannot_write_the_state_store(any_session, command):
    (_state() / "spaces.sqlite").write_text("")
    (_state() / "config.toml").write_text("")
    reason = _reason(_guard("codex", "Bash", any_session, command=command))
    if any_session.name == "Documents":  # personal: only the lock stops it
        assert "state store" in reason
    else:
        assert "space wall" in reason


def test_glob_matches_share_the_glob_write_status(work_spaces):
    rules = work_spaces.home / ".claude/rules"
    rules.mkdir(parents=True)
    match = str(rules / "git.md")
    (rules / "git.md").write_text("")

    def found(command):
        return wall_guard.targets(_payload("Bash", work_spaces.home, command=command))

    assert match in found("cp x ~/.claude/rule?/git.md").writes
    assert match in found("python3 w.py ~/.claude/rule?/git.md").maybe_writes
    reads = found("cat ~/.claude/rule?/git.md")
    assert match in reads.paths and match not in reads.writes + reads.maybe_writes


def test_ordinary_globbed_writes_stay_allowed(work_spaces):
    docs = work_spaces.home / "Documents"
    (docs / "a.tmp").write_text("")
    (docs / "b.tmp").write_text("")
    spaces.pin_space(None, None, "codex", "p", str(docs))
    assert _guard("codex", "Bash", docs, "p", command="rm ~/Documents/*.tmp") is None
    repo = work_spaces.acme / "repo"
    (repo / "src").mkdir()
    (repo / "src/a.pyc").write_text("")
    (repo / "src/b.pyc").write_text("")
    spaces.pin_space(None, None, "codex", "s", str(repo))
    assert _guard("codex", "Bash", repo, command="rm src/*.pyc") is None


# --- Size caps (fix round 1, M1) -----------------------------------------------------------------


def test_oversized_calls_are_denied_when_walls_exist(work_spaces):
    repo = work_spaces.acme / "repo"
    spaces.pin_space(None, None, "codex", "s", str(repo))
    long_command = "ls " + "a" * wall_guard.MAX_COMMAND
    assert "too long" in _reason(_guard("codex", "Bash", repo, command=long_command))
    assert _guard("codex", "Bash", repo, command="ls " + "a" * 1000) is None
    big = "x" * (wall_guard.MAX_STRING + 1)
    target = str(repo / "a.txt")
    assert "too long" in _reason(_guard("codex", "Write", repo, file_path=target, content=big))
    assert _guard("codex", "Write", repo, file_path=target, content="x" * 1000) is None


def test_oversized_calls_are_unchanged_without_walls(tmp_path):
    payload = _payload("Bash", tmp_path, "s", command="ls " + "a" * (wall_guard.MAX_COMMAND + 10))
    assert tool_guard.check(payload, None, "codex") is None


# --- Pin store errors (fix round 1, M2) ----------------------------------------------------------


def test_busy_pin_store_denies_with_its_own_message(work_spaces, monkeypatch):
    repo = work_spaces.acme / "repo"
    spaces.pin_space(None, None, "codex", "s", str(repo))
    monkeypatch.setattr(spaces, "PIN_READ_TIMEOUT", 0.05)
    blocker = spaces._pins()
    blocker.execute("BEGIN EXCLUSIVE")
    try:
        assert spaces.pinned_space(None, None, "codex", "s").id == spaces.PIN_STORE_UNAVAILABLE
        reason = _reason(_guard("codex", "Read", repo, file_path=str(repo / "a.py")))
    finally:
        blocker.rollback()
        blocker.close()
    assert "busy or unreadable" in reason
    assert _guard("codex", "Read", repo, file_path=str(repo / "a.py")) is None


# --- Fail closed and no-walls behaviour --------------------------------------------------------


def test_wall_errors_fail_closed(work_spaces, tmp_path, monkeypatch):
    def broken(*_args):
        raise RuntimeError("boom")

    monkeypatch.setattr(wall_guard, "check", broken)
    payload = _payload("Read", work_spaces.acme, file_path=str(work_spaces.acme / "a.py"))
    out = handle_hook(Engine(tmp_path / "r"), "claude-code", payload)
    assert "unavailable" in _reason(out)


def test_cli_without_a_store_still_walls(work_spaces, tmp_path, monkeypatch, capsys):
    def broken_engine(*_args, **_kwargs):
        raise OSError("registry unavailable")

    monkeypatch.setattr(cli, "Engine", broken_engine)
    payload = _payload(
        "Read", work_spaces.acme / "repo", file_path=str(work_spaces.beta / "repo/a.py")
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert cli.main(["--registry", str(tmp_path), "hook", "--client", "codex"]) == 0
    assert "'beta'" in _reason(json.loads(capsys.readouterr().out))


def test_no_company_means_no_walls_and_no_pins(tmp_path):
    """The autouse fixture leaves an empty work root: nothing walls, locks or pins."""
    state = tmp_path / "home-state"
    cwd = str(tmp_path)
    for payload in (
        _payload("Read", cwd, None, file_path="/etc/hosts"),
        _payload("Write", cwd, None, file_path=str(state / "spaces.sqlite"), content="x"),
        # A read: a shell write to a project-context database is denied everywhere (M5).
        _payload(
            "Bash", cwd, "s", command="sqlite3 -readonly ~/.project-context/spaces.sqlite .tables"
        ),
    ):
        assert tool_guard.check(payload, None, "codex") is None
    assert not (spaces.Path.home() / space_layout.STATE_DIR / "spaces.sqlite").exists()


# --- Final fix A1: the CLI chooses its space by its folder, so it must run in the pin's space


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize(
    "command",
    [
        "cd {scratch} && project-context search personal-id notes",
        "cd {scratch}; project-context fetch personal-id e1",
        "cd {scratch} && project-context record personal-id '{{}}'",
        "cd {scratch} && project-context knowledge personal-id x",
        "cd {scratch} && project-context decision personal-id x",
        "cd {scratch} && project-context verify-command personal-id 'touch {scratch}/x'",
        "cd {personal} && project-context search personal-id notes",
        "bash -c 'cd {scratch} && project-context search personal-id notes'",
        "cd {scratch} && uv run --project {repo} project-context search personal-id x",
        "cd {scratch} && python3 -m project_context search personal-id x",
        "uv run --directory {scratch} project-context search personal-id x",
        "env -C {scratch} project-context search personal-id x",
    ],
)
def test_company_cli_must_run_inside_the_pinned_space(work_spaces, tmp_path, client, command):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, client, repo)
    text = command.format(scratch=work_spaces.scratch, personal=work_spaces.personal, repo=repo)
    out = _call(engine, client, "Bash", repo, command=text)
    assert "space wall" in _reason(out), text


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_company_cli_from_a_scratch_cwd_is_denied(work_spaces, tmp_path, client):
    """Scratch folders are fine for other commands, but never for the CLI (no exemption)."""
    engine = _session(work_spaces, tmp_path, client, work_spaces.acme / "repo")
    assert _guard(client, "Bash", work_spaces.scratch, command="ls") is None
    out = _call(engine, client, "Bash", work_spaces.scratch, command="project-context projects")
    assert "space wall" in _reason(out)


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize(
    "command",
    [
        "CLAUDE_PROJECT_DIR={scratch} project-context search personal-id x",
        "export CLAUDE_PROJECT_DIR={scratch}; project-context search personal-id x",
        "export CLAUDE_PROJECT_DIR; project-context search personal-id x",
        "env CLAUDE_PROJECT_DIR={scratch} project-context search personal-id x",
        "env -u CLAUDE_PROJECT_DIR project-context search personal-id x",
        "env --unset=CLAUDE_PROJECT_DIR project-context projects",
        "CLAUDE_PROJECT_DIR+=x project-context projects",
        "CLAUDE_PROJECT_DIR={repo} ls",
    ],
)
def test_setting_claude_project_dir_is_uncheckable(work_spaces, tmp_path, client, command):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, client, repo)
    text = command.format(scratch=work_spaces.scratch, repo=repo)
    reason = _reason(_call(engine, client, "Bash", repo, command=text))
    assert "CLAUDE_PROJECT_DIR" in reason, text


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_cli_inside_the_pinned_space_is_allowed(work_spaces, tmp_path, client):
    repo = work_spaces.acme / "repo"
    _session(work_spaces, tmp_path, client, repo)
    assert _guard(client, "Bash", repo, command="project-context search acme-id notes") is None
    assert _guard(client, "Bash", repo, command="grep -rn CLAUDE_PROJECT_DIR src") is None
    docs = work_spaces.home / "Documents"
    spaces.pin_space(None, None, client, "p", str(docs))
    personal_cli = f"cd {work_spaces.scratch} && project-context search personal-id x"
    assert _guard(client, "Bash", docs, "p", command=personal_cli) is None


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_personal_cli_cannot_run_in_a_company(work_spaces, tmp_path, client):
    docs = work_spaces.home / "Documents"
    engine = _session(work_spaces, tmp_path, client, docs)
    text = f"cd {work_spaces.acme / 'repo'} && project-context search acme-id x"
    assert "space wall" in _reason(_call(engine, client, "Bash", docs, command=text))


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize(
    "command",
    [
        # Round 2: the folder the CLI runs in is chosen by find, fd or tmux.
        "find {repo} -execdir project-context search personal-id q ';'",
        "find /usr -maxdepth 0 -execdir project-context search personal-id q ';'",
        "find /usr -maxdepth 0 -okdir project-context search personal-id q ';'",
        "fd --base-directory {scratch} -x project-context projects",
        "fd --base-directory={scratch} -x project-context projects",
        "tmux new-session -d -c {scratch} 'project-context search personal-id q'",
        "tmux new-session -d -c {scratch} project-context search personal-id q",
        # Loop variables and allexport set the variable without an assignment word.
        "set -a; for CLAUDE_PROJECT_DIR in {scratch}; do project-context search p q; done",
        "for CLAUDE_PROJECT_DIR in {scratch}; do project-context projects; done",
        "select CLAUDE_PROJECT_DIR in {scratch}; do project-context projects; done",
        "for PROJECT_CONTEXT_WORK_ROOT in {scratch}; do project-context projects; done",
        "set -o allexport; project-context projects",
        "setopt allexport; project-context projects",
        "setopt ALL_EXPORT; project-context projects",
        "CLAUDE_PROJECT_DIR[0]={scratch} project-context projects",
        "PROJECT_CONTEXT_WORK_ROOT={scratch} project-context projects",
        "export PROJECT_CONTEXT_WORK_ROOT={scratch}; project-context projects",
        "env -u PROJECT_CONTEXT_WORK_ROOT project-context projects",
        # A renamed or linked CLI.
        "ln -s /usr/local/bin/project-context {scratch}/pc && cd {scratch} && ./pc search p q",
        "cp /usr/local/bin/project-context {scratch}/pc && cd {scratch} && ./pc search p q",
    ],
)
def test_round_two_cli_bypasses_are_denied(work_spaces, tmp_path, client, command):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, client, repo)
    text = command.format(scratch=work_spaces.scratch, repo=repo)
    out = _call(engine, client, "Bash", repo, command=text)
    assert "space wall" in _reason(out), text


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_a_linked_cli_that_already_exists_is_recognised(work_spaces, tmp_path, client):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, client, repo)
    real = work_spaces.scratch / "bin" / "project-context"
    real.parent.mkdir()
    real.write_text("#!/bin/sh\n")
    (work_spaces.scratch / "pc").symlink_to(real)
    text = f"cd {work_spaces.scratch} && ./pc search personal-id q"
    assert "space wall" in _reason(_call(engine, client, "Bash", repo, command=text))


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize(
    "command",
    [
        "uv run --directory {repo} project-context search acme-id q",
        "uv run --directory={repo} project-context search acme-id q",
        "env -C {repo} project-context projects",
        "git commit -m 'project-context search now works'",
        "echo 'project-context search acme-id q'",
        "for name in a b; do echo $name; done",
    ],
)
def test_in_space_launchers_and_mentions_stay_allowed(work_spaces, tmp_path, client, command):
    repo = work_spaces.acme / "repo"
    _session(work_spaces, tmp_path, client, repo)
    text = command.format(repo=repo)
    out = _guard(client, "Bash", repo, command=text)
    if "$name" in text:  # an expansion is unparseable anyway; only the loop must not be blamed
        assert "CLAUDE_PROJECT_DIR" not in _reason(out)
    else:
        assert out is None, text


# --- Round 4: bypasses proven end to end by the adversarial review ---------------------------


def _linked_skill(work_spaces):
    """~/.claude/skills/demo -> a personal repository's home/skills/demo (as the installer
    links shared skills to this repo)."""
    source = work_spaces.home / "Documents" / "dotfiles" / "home" / "skills" / "demo"
    source.mkdir(parents=True, exist_ok=True)
    skills = work_spaces.home / ".claude" / "skills"
    skills.mkdir(parents=True, exist_ok=True)
    link = skills / "demo"
    if not link.exists():
        link.symlink_to(source, target_is_directory=True)
    return link


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize(
    "command",
    [
        "noglob cd; noglob cd .claude/skills/demo; project-context search personal-id q",
        "noglob cd; noglob cd .claude/skills/demo; project-context verify-command p 'rm -r x'",
        "nocorrect cd {scratch}; project-context projects",
        "builtin cd {scratch}; project-context projects",
        "- cd {scratch}; project-context projects",
        "noglob command cd {scratch}; project-context projects",
        "sqlite3 ':memory:' '.shell project-context forget personal-id x'",
        "ed -s {scratch}/f <<< '!project-context search personal-id q'",
        "expect -c 'spawn project-context search personal-id q'",
        "tmux new 'true; project-context search personal-id q'",
        "perl -e 'system(q{{project-context projects}})'",
        "python3 -c 'import os; os.system(\"project-context projects\")'",
        'node -e \'require("child_process").execSync("python3 -m project_context projects")\'',
    ],
)
def test_round_four_bypasses_are_denied(work_spaces, tmp_path, client, command):
    repo = work_spaces.acme / "repo"
    _linked_skill(work_spaces)
    engine = _session(work_spaces, tmp_path, client, repo)
    text = command.format(scratch=work_spaces.scratch)
    out = _call(engine, client, "Bash", repo, command=text)
    assert "space wall" in _reason(out), text


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_inherited_claude_project_dir_outside_the_pin_denies_the_cli(
    work_spaces, tmp_path, monkeypatch, client
):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, client, repo)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(work_spaces.scratch))
    out = _call(engine, client, "Bash", repo, command="project-context projects")
    assert "space wall" in _reason(out)
    assert _guard(client, "Bash", repo, command="ls") is None  # only CLI segments


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize("target", [".claude", "sub", "skills/demo"])
def test_a_bare_cd_with_cdpath_set_is_uncheckable(
    work_spaces, tmp_path, monkeypatch, client, target
):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, client, repo)
    monkeypatch.setenv("CDPATH", str(work_spaces.home))
    text = f"cd {target}; project-context projects"
    assert "CDPATH" in _reason(_call(engine, client, "Bash", repo, command=text))
    assert _guard(client, "Bash", repo, command="cd ./src; ls") is None


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize(
    "command",
    [
        "uv run --project packages/project_context pytest -q",
        "cd packages/project_context && ls",
        "grep -rn 'project-context search' docs",
        "cat 'notes about project-context forget'",
        "git commit -m 'project-context: fix the search'",
        "git log --grep='project-context search'",
        "echo 'run project-context search later'",
        "project-context search acme-id 'project-context notes'",
        "bash -c 'project-context search acme-id q'",
        "ls ~/.project-context-tools",
    ],
)
def test_mentions_that_run_nothing_stay_allowed(work_spaces, tmp_path, client, command):
    repo = work_spaces.acme / "repo"
    (repo / "packages" / "project_context").mkdir(parents=True, exist_ok=True)
    _session(work_spaces, tmp_path, client, repo)
    assert _guard(client, "Bash", repo, command=command) is None, command


@pytest.mark.parametrize("via", ["cwd", "variable"])
def test_cli_refuses_a_folder_reached_through_a_shared_config_link(
    work_spaces, tmp_path, monkeypatch, capsys, via
):
    """Round 4: ~/.claude/skills/<x> links into a repository; its realpath is refused too."""
    link = _linked_skill(work_spaces)
    if via == "cwd":
        monkeypatch.chdir(link)  # getcwd() reports the real folder
    else:
        monkeypatch.chdir(work_spaces.acme / "repo")
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(link))
    assert cli.main(["--registry", str(tmp_path / "registry"), "projects"]) == 1
    assert "space folder" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["mcp"],
        ["register", "{folder}"],
        ["restore", "{folder}/snap", "{folder}/new"],
        ["resolve", "--client", "codex", "--session", "s"],
    ],
)
def test_store_opening_commands_are_base_checked(work_spaces, tmp_path, monkeypatch, capsys, argv):
    started = []
    monkeypatch.setattr(mcp_server, "serve", lambda engine: started.append(engine))
    monkeypatch.chdir(work_spaces.scratch)
    args = [part.format(folder=work_spaces.scratch) for part in argv]
    assert cli.main(["--registry", str(tmp_path / "registry"), *args]) == 1
    assert "space folder" in capsys.readouterr().err
    assert started == []  # the MCP server never starts from a refused folder


def test_mcp_starts_from_a_space_folder(work_spaces, tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(mcp_server, "serve", lambda engine: started.append(engine))
    monkeypatch.chdir(work_spaces.acme / "repo")
    assert cli.main(["--registry", str(tmp_path / "registry"), "mcp"]) == 0
    assert len(started) == 1


# --- Round 2: the CLI refuses to read memory from a folder walls cannot attribute -----------


@pytest.mark.parametrize("where", ["scratch", "root", "usr", "home", "cache", "cabinet"])
def test_cli_refuses_reachable_non_space_folders_while_walls_exist(
    work_spaces, tmp_path, monkeypatch, capsys, where
):
    registry = tmp_path / "registry"
    folders = {
        "scratch": work_spaces.scratch,
        "root": Path("/"),
        "usr": Path("/usr"),
        "home": work_spaces.home,
        "cache": work_spaces.home / ".cache",
        "cabinet": work_spaces.home / ".claude-spaces" / "acme",
    }
    folder = folders[where]
    folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(folder)
    assert cli.main(["--registry", str(registry), "projects"]) == 1
    assert "space folder" in capsys.readouterr().err
    monkeypatch.chdir(work_spaces.acme / "repo")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(folder))  # the variable wins, as for the space
    assert cli.main(["--registry", str(registry), "projects"]) == 1


@pytest.mark.parametrize("where", ["acme", "personal", "documents"])
def test_cli_runs_in_space_and_normal_personal_folders(work_spaces, tmp_path, monkeypatch, where):
    folder = {
        "acme": work_spaces.acme / "repo",
        "personal": work_spaces.personal / "repo",
        "documents": work_spaces.home / "Documents",
    }[where]
    monkeypatch.chdir(folder)
    assert cli.main(["--registry", str(tmp_path / "registry"), "projects"]) == 0


def test_cli_runs_anywhere_without_walls(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--registry", str(tmp_path / "registry"), "projects"]) == 0


def test_plain_doctor_from_root_is_refused_while_walls_exist(work_spaces, monkeypatch, capsys):
    """Round 3: no exemption; `cd / && project-context doctor` would read personal indexes."""
    monkeypatch.chdir("/")
    assert cli.main(["doctor", "--check", "rule_budget", "--no-network"]) == 1
    assert "space folder" in capsys.readouterr().err


def test_launch_agent_doctor_any_space_runs_from_root(work_spaces, tmp_path, monkeypatch, capsys):
    """The LaunchAgent's `doctor --any-space` (launchd starts it in /) refreshes every
    space's indexes; health.json stays counts only (no project ids, names or paths)."""

    engine = Engine()
    ids = [
        engine.register(work_spaces.acme / "repo", "acme-app")["project_id"],
        engine.register(work_spaces.personal / "repo", "notes-app")["project_id"],
    ]
    refreshed = []
    monkeypatch.setattr(
        retrieval,
        "refresh_indexes",
        lambda engine, project_id, max_graph_bytes=None: refreshed.append(project_id) or [],
    )
    monkeypatch.chdir("/")
    cli.main(["doctor", "--any-space", "--no-network"])
    out = capsys.readouterr()
    assert "space folder" not in out.err
    assert sorted(refreshed) == sorted(ids)
    saved = health.status_path().read_text()
    for text in (*ids, "acme-app", "notes-app", str(work_spaces.root)):
        assert text not in saved


# --- Final fix A2: project-context MCP tools are walled by the pin, not the server's folder --


def _two_projects(work_spaces, tmp_path, client, cwd):
    engine = Engine(tmp_path / "registry")
    acme = engine.register(work_spaces.acme / "repo", "acme-repo")["project_id"]
    personal = engine.register(work_spaces.personal / "repo", "notes-repo")["project_id"]
    spaces.pin_space(engine, None, client, "s", str(cwd))
    return engine, acme, personal


def _mcp(engine, client, cwd, tool, **args):
    for name in (f"mcp__project-context__{tool}", f"mcp__project_context__{tool}"):
        yield tool_guard.check(_payload(name, cwd, **args), engine, client)


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize(
    "tool",
    [
        "search_context",
        "fetch_evidence",
        "claim_extraction",
        "record_event",
        "record_decision",
        "record_knowledge",
        "get_project_status",
        "bind_session",
    ],
)
def test_company_session_mcp_tools_see_only_its_projects(work_spaces, tmp_path, client, tool):
    repo = work_spaces.acme / "repo"
    engine, acme, personal = _two_projects(work_spaces, tmp_path, client, repo)
    for out in _mcp(engine, client, repo, tool, project_id=personal, query="x"):
        assert "space wall" in _reason(out)
    for out in _mcp(engine, client, repo, tool, project_id=acme, query="x"):
        assert out is None


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_mcp_resolve_project_refs_are_walled(work_spaces, tmp_path, client):
    repo = work_spaces.acme / "repo"
    engine, _acme, personal = _two_projects(work_spaces, tmp_path, client, repo)
    for ref in (personal, "notes-repo"):
        for out in _mcp(engine, client, repo, "resolve_project", explicit_ref=ref):
            assert "space wall" in _reason(out), ref
    roots = [str(work_spaces.scratch)]  # neutral scratch is still not the company's space
    for out in _mcp(engine, client, repo, "resolve_project", workspace_roots=roots):
        assert "space wall" in _reason(out)
    for out in _mcp(engine, client, repo, "resolve_project", explicit_ref="acme-repo"):
        assert out is None


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_personal_session_mcp_tools_cannot_reach_a_company(work_spaces, tmp_path, client):
    docs = work_spaces.home / "Documents"
    engine, acme, personal = _two_projects(work_spaces, tmp_path, client, docs)
    for out in _mcp(engine, client, docs, "search_context", project_id=acme, query="x"):
        assert "space wall" in _reason(out)
    for out in _mcp(engine, client, docs, "search_context", project_id=personal, query="x"):
        assert out is None


def test_mcp_tool_without_a_registry_is_denied(work_spaces):
    repo = work_spaces.acme / "repo"
    spaces.pin_space(None, None, "codex", "s", str(repo))
    out = _guard("codex", "mcp__project-context__search_context", repo, project_id="p", query="x")
    assert "space wall" in _reason(out)


# --- Final fix B1: a sealed or unreadable pin is said out loud on every context event -------

_EVENTS = {
    "SessionStart": {"source": "startup"},
    "UserPromptSubmit": {"prompt": "what next?"},
    "Stop": {"last_assistant_message": "done", "stop_hook_active": False},
}


def _event_call(engine, client, cwd, event):
    payload = {"hook_event_name": event, "session_id": "s", "cwd": str(cwd), **_EVENTS[event]}
    return handle_hook(engine, client, payload)


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize("event", list(_EVENTS))
def test_corrupt_pin_is_visible_on_context_events(work_spaces, tmp_path, client, event):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, client, repo)
    with spaces._pins() as db:
        db.execute("UPDATE pins SET record='not json'")
    db.close()
    out = _event_call(engine, client, repo, event)
    assert wall_guard.SEALED_NOTICE.format(why="space sealed") in out["systemMessage"]
    assert "Stop checks skipped" in out["systemMessage"]
    assert "clarification receipt" not in json.dumps(out).lower()
    assert "decision" not in out  # a sealed session is never blocked at Stop


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize("event", list(_EVENTS))
def test_busy_pin_store_is_visible_on_context_events(
    work_spaces, tmp_path, monkeypatch, client, event
):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, client, repo)
    monkeypatch.setattr(spaces, "PIN_READ_TIMEOUT", 0.05)
    lock = sqlite3.connect(spaces.state_dir() / "spaces.sqlite", isolation_level=None)
    try:
        lock.execute("BEGIN EXCLUSIVE")
        out = _event_call(engine, client, repo, event)
    finally:
        lock.close()
    message = out["systemMessage"]
    assert wall_guard.SEALED_NOTICE.format(why="space pin unavailable") in message
    assert "spaces.sqlite" not in json.dumps(out)


def test_sealed_prompt_also_tells_the_model(work_spaces, tmp_path):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, "codex", repo)
    with spaces._pins() as db:
        db.execute("UPDATE pins SET record='not json'")
    db.close()
    out = _event_call(engine, "codex", repo, "UserPromptSubmit")
    assert "Stop checks skipped" in out["hookSpecificOutput"]["additionalContext"]


# --- Final fix C2: deny reasons name only the exception type --------------------------------


def test_wall_errors_name_only_the_exception_type(work_spaces, monkeypatch):
    repo = work_spaces.acme / "repo"
    spaces.pin_space(None, None, "codex", "s", str(repo))

    def broken(*_args):
        raise ValueError("/Users/someone/private/path")

    monkeypatch.setattr(wall_guard, "_decide", broken)
    reason = _reason(_guard("codex", "Read", repo, file_path="a.py"))
    assert "ValueError" in reason and "/Users/someone" not in reason


@pytest.mark.parametrize("target", ["pinned_space", "pin_space"])
def test_pin_errors_name_only_the_exception_type(work_spaces, monkeypatch, target):
    def broken(*_args):
        raise OSError("/Users/someone/.project-context/spaces.sqlite is read-only")

    monkeypatch.setattr(spaces, target, broken)
    reason = _reason(_guard("codex", "Read", work_spaces.acme / "repo", "fresh", file_path="a"))
    assert "OSError" in reason and "/Users/someone" not in reason


# --- Final fix A3: a tool input that is not an object cannot be checked ---------------------


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize("key", ["tool_input", "arguments"])
def test_string_tool_input_is_denied(work_spaces, tmp_path, client, key):
    repo = work_spaces.acme / "repo"
    engine = _session(work_spaces, tmp_path, client, repo)
    for tool, raw in (
        ("Write", str(work_spaces.beta / "repo/a.py")),
        (
            "apply_patch",
            f"*** Begin Patch\n*** Add File: {work_spaces.beta / 'repo/b.py'}\n+x\n*** End Patch\n",
        ),
    ):
        payload = {"hook_event_name": "PreToolUse", "cwd": str(repo), "session_id": "s"}
        payload.update(tool_name=tool, **{key: raw})
        reason = _reason(handle_hook(engine, client, payload))
        assert "could not be checked" in reason, tool


def test_string_tool_input_is_denied_without_walls(tmp_path):
    payload = {"hook_event_name": "PreToolUse", "cwd": str(tmp_path), "tool_name": "Write"}
    payload["tool_input"] = "x"
    assert "could not be checked" in _reason(tool_guard.check(payload, None, "codex"))
    payload["tool_input"] = ""  # empty: nothing to check
    assert tool_guard.check(payload, None, "codex") is None


# --- Final fix C3: a namespaced tool name is generic for the path scan ----------------------


@pytest.mark.parametrize("tool", ["fs.read", "files.read_text", "srv__read"])
def test_namespaced_tool_names_scan_every_argument(work_spaces, tool):
    repo = work_spaces.acme / "repo"
    spaces.pin_space(None, None, "codex", "s", str(repo))
    out = _guard("codex", tool, repo, target=str(work_spaces.beta / "repo/a.py"))
    assert "'beta'" in _reason(out)
