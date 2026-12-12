import hashlib
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from project_context import cli, health, knowledge, retrieval, spaces
from project_context.hooks import handle_hook

OWNER = "project-context-environment"
EVENTS = ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "PostCompact"]


def _install(home: Path) -> Path:
    """Leave what the installer leaves: runtime, hook configs, journal and Codex trust entries."""
    binary = home / "bin/project-context"
    binary.parent.mkdir(parents=True)
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(0o755)
    journal: dict = {
        "owner": OWNER,
        "hooks": {},
        "mcp": {"claude-code": {}},
        # Task 56: the installer records itself and a checksum manifest.
        "installer": str(Path(__file__).resolve().parents[3] / "scripts/install-environment.py"),
        "manifest": {"shared": {}},
    }
    trust = []
    for client, name in (("claude-code", ".claude/settings.json"), ("codex", ".codex/hooks.json")):
        command = shlex.quote(str(binary)) + " hook --client " + client
        config = home / name
        handler = {"type": "command", "command": command, "statusMessage": OWNER}
        config.write_text(json.dumps({"hooks": {e: [{"hooks": [handler]}] for e in EVENTS}}))
        journal["hooks"][client] = {"config": str(config), "command": command, "events": EVENTS}
        if client == "codex":
            for event in EVENTS:
                key = f"{config}:{health._snake(event)}:0:0"
                trust.append(f'[hooks.state."{key}"]\ntrusted_hash = "sha256:{"0" * 64}"\n')
    (home / ".codex/config.toml").write_text("[hooks]\n" + "\n".join(trust))
    (home / health.JOURNAL_NAME).write_text(json.dumps(journal))
    return binary


def _doctor(*names: str) -> int:
    return cli.main(["doctor", *[arg for name in names for arg in ("--check", name)]])


def test_installation_checks_pass_on_a_clean_install(health_home, monkeypatch):
    _install(health_home)
    monkeypatch.setattr(health, "_mcp_initialize", lambda command: True)
    results = health.run(["hooks_registered", "codex_hook_trust", "hook_commands_executable"])
    assert all(result.ok for result in results), results
    assert health.run(["mcp_reachable"])[0].ok


def test_codex_trust_is_read_next_to_the_registered_hooks_file(health_home, monkeypatch):
    """Final fix C10: the trust state lives in the config.toml beside the journaled hooks.json,
    even when CODEX_HOME now points elsewhere (a cabinet)."""
    _install(health_home)
    other = health_home / ".codex-spaces/acme"
    other.mkdir(parents=True)
    (other / "config.toml").write_text('model = "x"\n')
    monkeypatch.setenv("CODEX_HOME", str(other))
    result = health.run(["codex_hook_trust"])[0]
    assert result.ok and not result.detail.startswith("unknown"), result


def test_missing_hook_fails_doctor_and_reaches_the_card(health_home, capsys):
    _install(health_home)
    settings = health_home / ".claude/settings.json"
    data = json.loads(settings.read_text())
    del data["hooks"]["Stop"]
    settings.write_text(json.dumps(data))
    assert _doctor("hooks_registered") == 1
    out = json.loads(capsys.readouterr().out)
    assert "claude-code:Stop" in out["health"]["checks"][0]["detail"]
    assert any(line.startswith("hooks_registered:") for line in health.failures_for_card())


def test_untrusted_codex_hook_fails_and_unknown_state_degrades(health_home):
    _install(health_home)
    config = health_home / ".codex/config.toml"
    config.write_text(config.read_text().replace(":stop:0:0", ":stop:9:9"))
    result = health.run(["codex_hook_trust"])[0]
    assert not result.ok and "Stop[0]" in result.detail
    assert "never writes trust" in result.fix
    config.write_text('model = "x"\n')
    unknown = health.run(["codex_hook_trust"])[0]
    assert unknown.ok and unknown.detail.startswith("unknown")
    assert unknown.fix == health.CODEX_TRUST_FIX


def test_non_executable_hook_command_fails(health_home):
    binary = _install(health_home)
    binary.chmod(0o644)
    assert _doctor("hook_commands_executable") == 1


def test_mcp_check_skips_without_network_and_fails_without_answer(health_home, monkeypatch):
    _install(health_home)
    assert health.run(["mcp_reachable"], network=False)[0].detail == health.SKIPPED
    monkeypatch.setattr(health, "_mcp_initialize", lambda command: False)
    assert _doctor("mcp_reachable") == 1


def _load_installer():
    import importlib.util

    repo = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location(
        "installer", repo / "scripts/install-environment.py"
    )
    assert spec and spec.loader
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    return installer


def test_conftest_stubs_the_installers_launchctl_variable():
    # conftest names the variable literally; this keeps it equal to the installer's constant.
    installer = _load_installer()
    assert os.environ.get(installer.LAUNCHCTL_STUB_ENV)


def _run_real_installer(home: Path, monkeypatch, *args: str) -> int:
    """Run scripts/install-environment.py into `home` with stub clients and capabilities."""
    installer = _load_installer()
    stubs = home / "stub-bin"
    stubs.mkdir(exist_ok=True)
    for name, output in (("claude", ""), ("codex", ""), ("node", "v22.0.0"), ("pnpm", "10.0.0")):
        stub = stubs / name
        stub.write_text(f"#!/bin/sh\necho {output}\nexit 0\n")
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(stubs) + os.pathsep + os.environ.get("PATH", ""))
    capabilities = home / "capabilities"
    for capability in (
        ".understand-anything/repo/understand-anything-plugin/skills/understand/SKILL.md",
        ".understand-anything/repo/understand-anything-plugin/skills/understand-knowledge/SKILL.md",
        ".codex/plugins/cache/openai-curated/superpowers/test/skills/using-superpowers/SKILL.md",
        ".claude/plugins/cache/ui-ux-pro-max-skill/ui-ux-pro-max/test/.claude/skills/ui-ux-pro-max/scripts/search.py",
    ):
        target = capabilities / capability
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("fixture")
    binary = home / "bin/project-context"
    if not binary.exists():
        binary.parent.mkdir(parents=True)
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
    return int(
        installer.main(
            [
                "--profile-root",
                str(home),
                "--capability-root",
                str(capabilities),
                "--runtime-command",
                str(binary),
                *args,
            ]
        )
    )


def test_real_installer_journal_satisfies_hook_checks(health_home, monkeypatch, capsys):
    assert _run_real_installer(health_home, monkeypatch) == 0
    capsys.readouterr()
    checks = ["hooks_registered", "hook_commands_executable"]
    results = health.run(checks, network=False)
    assert all(result.ok for result in results), results
    journal = json.loads((health_home / health.JOURNAL_NAME).read_text())
    assert journal["owner"] == OWNER
    assert set(journal["hooks"]) == {"claude-code", "codex"}
    assert "PostCompact" in journal["hooks"]["codex"]["events"]
    settings = health_home / ".claude/settings.json"
    data = json.loads(settings.read_text())
    del data["hooks"]["Stop"]
    settings.write_text(json.dumps(data))
    registered = health.run(["hooks_registered"], network=False)[0]
    assert not registered.ok and "claude-code:Stop" in registered.detail


def test_missing_journal_fails_installation_checks(health_home):
    assert not health.run(["hooks_registered"])[0].ok
    assert not health.run(["hook_commands_executable"])[0].ok


def test_status_file_merge_staleness_and_card(health_home):
    assert health.is_stale() and health.failures_for_card() == []
    path = health.write_status([health.CheckResult(name, True, "fine") for name in health.CHECKS])
    assert path == health_home / ".project-context/health.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert not health.is_stale()
    health.write_status([health.CheckResult("hooks_registered", False, "gone", "./setup.sh")])
    data = health.load_status()
    assert data is not None and data["ok"] is False
    assert len(data["checks"]) == len(health.CHECKS)
    assert health.failures_for_card() == ["hooks_registered: gone (fix: ./setup.sh)"]
    health.write_status([health.CheckResult("hooks_registered", True, health.SKIPPED)])
    assert health.failures_for_card() == ["hooks_registered: gone (fix: ./setup.sh)"]
    data = health.load_status()
    assert data is not None
    data["checked_at"] = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    path.write_text(json.dumps(data))
    assert health.is_stale() and not health.is_stale(hours=48)


def test_card_lists_few_short_lines(health_home):
    health.write_status([health.CheckResult(n, False, "x" * 400, "fix") for n in health.CHECKS])
    lines = health.failures_for_card()
    assert len(lines) == min(health.CARD_LIMIT, len(health.CHECKS))
    assert all(len(line) <= health.CARD_LINE_CHARS for line in lines)


def test_unknown_and_crashing_checks(health_home, monkeypatch):
    with pytest.raises(ValueError, match="Unknown health check"):
        health.run(["nope"])

    def boom() -> health.CheckResult:
        raise RuntimeError("x")

    monkeypatch.setitem(health.CHECKS, "hooks_registered", boom)
    result = health.run(["hooks_registered"])[0]
    assert not result.ok and "RuntimeError" in result.detail
    assert result.name == "hooks_registered"


# --- Carry-forwards from the Task 38/42 reviews ---------------------------------------------


def test_failing_checks_called_directly(health_home, monkeypatch):
    """The checks behind the doctor-dependent tests above, called directly (doctor: Task 52)."""
    binary = _install(health_home)
    settings = health_home / ".claude/settings.json"
    data = json.loads(settings.read_text())
    del data["hooks"]["Stop"]
    settings.write_text(json.dumps(data))
    missing = health.run(["hooks_registered"])[0]
    assert not missing.ok and "claude-code:Stop" in missing.detail
    binary.chmod(0o644)
    broken = health.run(["hook_commands_executable"])[0]
    assert not broken.ok and str(binary) in broken.detail
    monkeypatch.setattr(health, "_mcp_initialize", lambda command: False)
    mcp = health.run(["mcp_reachable"])[0]
    assert not mcp.ok and "did not answer initialize" in mcp.detail


def test_health_home_isolates_home_and_both_client_folders(health_home):
    assert Path.home() == health_home
    for client, folder in (("claude-code", ".claude"), ("codex", ".codex")):
        assert spaces.client_config_dir(client) == health_home / folder
    assert spaces.state_path() == health_home / ".project-context"
    assert health.status_path() == health_home / ".project-context/health.json"


def test_status_path_does_not_create_the_state_folder(health_home):
    health.status_path()
    assert health.is_stale()  # reading creates nothing either
    health.load_status()
    health.failures_for_card()
    assert not (health_home / ".project-context").exists()
    health.write_status([health.CheckResult("hooks_registered", True, "fine")])
    state = health_home / ".project-context"
    assert state.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    "content",
    [
        "",
        '{"version": 1, "checked_at": "2026-',  # truncated
        "\x00\xff garbage",
        "[]",
        '"text"',
        "7",
        "null",
        '{"checked_at": 7, "checks": "nope"}',
        '{"checked_at": ["x"], "checks": [1, "a", null]}',
        '{"checked_at": "not a time", "checks": {"name": "x"}}',
    ],
)
def test_a_broken_status_file_is_stale_or_absent_and_never_raises(health_home, content):
    path = health.status_path()
    path.parent.mkdir(mode=0o700)
    path.write_bytes(content.encode("utf-8", "surrogateescape"))
    assert health.is_stale() is True
    assert health.failures_for_card() == []
    data = health.load_status()
    assert data is None or isinstance(data.get("checks"), list)
    # A broken file is replaced by the next write, not merged into a crash.
    health.write_status([health.CheckResult("hooks_registered", False, "gone")])
    assert health.failures_for_card() == ["hooks_registered: gone"]


def test_a_future_checked_at_counts_as_stale(health_home):
    path = health.write_status([health.CheckResult(n, True, "fine") for n in health.CHECKS])
    data = json.loads(path.read_text())
    data["checked_at"] = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    path.write_text(json.dumps(data))
    assert health.is_stale()


def test_write_status_uses_a_unique_temp_file_and_leaves_none_behind(health_home, monkeypatch):
    temps: list[str] = []
    real_replace = os.replace

    def replace(src, dst):
        temps.append(str(src))
        return real_replace(src, dst)

    monkeypatch.setattr(health.os, "replace", replace)
    health.write_status([health.CheckResult("hooks_registered", True, "a")])
    health.write_status([health.CheckResult("hooks_registered", True, "b")])
    assert len(set(temps)) == 2
    assert all(Path(temp).parent == health.status_path().parent for temp in temps)
    assert sorted(p.name for p in health.status_path().parent.iterdir()) == ["health.json"]


def test_concurrent_writers_never_leave_a_broken_file(health_home):
    errors: list[BaseException] = []

    def writer(index: int) -> None:
        try:
            for round_ in range(20):
                detail = f"writer {index} round {round_}"
                health.write_status([health.CheckResult("hooks_registered", False, detail)])
        except BaseException as exc:  # noqa: BLE001 - collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    data = health.load_status()
    assert data is not None and data["checks"][0]["name"] == "hooks_registered"
    assert sorted(p.name for p in health.status_path().parent.iterdir()) == ["health.json"]


def test_a_failed_write_removes_its_temp_file(health_home, monkeypatch):
    def fail(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(health.os, "replace", fail)
    with pytest.raises(OSError):
        health.write_status([health.CheckResult("hooks_registered", True, "a")])
    assert list(health.status_path().parent.iterdir()) == []


def test_offline_run_touches_no_network_and_starts_no_process(health_home, monkeypatch):
    _install(health_home)

    def forbidden(*args, **kwargs):
        raise AssertionError("network or subprocess used by run(network=False)")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(health, "_mcp_initialize", forbidden)
    results = health.run(network=False)
    assert [result.name for result in results] == list(health.CHECKS)
    skipped = {result.name for result in results if result.detail == health.SKIPPED}
    assert skipped == set(health.NETWORK_CHECKS) and skipped
    assert all(result.ok for result in results if result.name not in skipped), results
    assert all(result.skipped and not result.ok for result in results if result.name in skipped)


def test_mcp_probe_captures_output_closes_stdin_and_has_a_timeout(health_home, monkeypatch):
    seen: dict = {}

    def fake_run(command, **kwargs):
        seen.update(kwargs, command=command)
        reply = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}})
        return subprocess.CompletedProcess(command, 0, "noise\n" + reply + "\n", "")

    monkeypatch.setattr(health.subprocess, "run", fake_run)
    assert health._mcp_initialize("/bin/project-context") is True
    assert seen["command"] == ["/bin/project-context", "mcp"]
    assert seen["capture_output"] is True and seen["timeout"] == health.MCP_TIMEOUT
    assert seen["input"].startswith("{") and seen.get("stdin") is None

    seen.clear()
    health._run(["true"])
    assert seen["stdin"] == subprocess.DEVNULL and seen["capture_output"] is True
    assert seen["timeout"] == health.COMMAND_TIMEOUT


def test_a_hanging_mcp_server_is_abandoned_within_the_timeout(health_home, monkeypatch):
    script = health_home / "hang"
    script.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    script.chmod(0o755)
    monkeypatch.setattr(health, "MCP_TIMEOUT", 0.3)
    began = datetime.now(UTC)
    assert health._mcp_initialize(str(script)) is False
    assert datetime.now(UTC) - began < timedelta(seconds=10)


def _fake_values() -> tuple[str, str]:
    """An undetectable config value and one the redactor recognises, built from pieces."""
    plain = "zq" + "plainvalue" + "7731"
    token = "gh" + "p_" + "Kx9" * 12
    return plain, token


def test_details_and_fixes_never_carry_config_values(health_home, monkeypatch):
    plain, token = _fake_values()
    binary = _install(health_home)
    journal = json.loads((health_home / health.JOURNAL_NAME).read_text())
    # Claude: an env-prefixed command holding a value, plus an unparsable one.
    settings = health_home / ".claude/settings.json"
    data = json.loads(settings.read_text())
    prefixed = f"API_KEY={plain} {shlex.quote(str(binary))}-missing hook"
    broken = f"'{plain} {token}"
    data["hooks"]["Stop"] = [
        {"hooks": [{"type": "command", "command": prefixed, "statusMessage": OWNER}]},
        {"hooks": [{"type": "command", "command": broken, "statusMessage": OWNER}]},
    ]
    data["env"] = {"API_KEY": plain, "OTHER": token}
    settings.write_text(json.dumps(data))
    journal["hooks"]["claude-code"]["command"] = prefixed
    # MCP registrations with values in their command and env, and a server path holding a token.
    journal["mcp"] = {
        "claude-code": {
            "leaky": {"command": f"/nowhere/{token}", "env": {"KEY": plain}},
            "plain": {"command": f"--key={plain}"},
        }
    }
    (health_home / health.JOURNAL_NAME).write_text(json.dumps(journal))
    (health_home / ".mcp.json").write_text(json.dumps({"mcpServers": {"x": {"env": {"K": plain}}}}))
    codex = health_home / ".codex/config.toml"
    codex.write_text(f'api_key = "{plain}"\n' + codex.read_text().replace(":stop:0:0", ":stop:5:5"))
    monkeypatch.setattr(health, "_mcp_initialize", lambda command: False)
    results = health.run()
    assert any(not result.ok for result in results)
    for result in results:
        for text in (result.detail, result.fix):
            assert plain not in text and token not in text, result
    health.write_status(results)
    stored = health.status_path().read_text()
    assert plain not in stored and token not in stored
    for line in health.failures_for_card():
        assert plain not in line and token not in line


def test_run_redacts_every_detail_and_fix(health_home, monkeypatch):
    _, token = _fake_values()

    def leaky() -> health.CheckResult:
        return health.CheckResult("hooks_registered", False, f"saw {token}", f"use {token}")

    monkeypatch.setitem(health.CHECKS, "hooks_registered", leaky)
    result = health.run(["hooks_registered"])[0]
    assert token not in result.detail and token not in result.fix
    assert result.detail.startswith("saw ")


@pytest.mark.parametrize(
    "journal",
    [
        {},
        {"owner": OWNER},
        {"owner": OWNER, "hooks": {}},
        {"owner": OWNER, "hooks": "nope", "mcp": ["x"]},
        {"owner": OWNER, "hooks": {"codex": "x", "claude-code": None}, "mcp": {"codex": 3}},
        {"hooks": {"claude-code": {"events": "Stop", "command": 5, "config": 9}}},
        ["not", "a", "dict"],
    ],
)
def test_missing_or_malformed_journal_keys_say_not_installed(health_home, monkeypatch, journal):
    (health_home / health.JOURNAL_NAME).write_text(json.dumps(journal))
    monkeypatch.setattr(health, "_mcp_initialize", lambda command: True)
    results = {result.name: result for result in health.run()}
    for result in results.values():
        assert not result.detail.startswith("check error"), result
    assert not results["hooks_registered"].ok
    assert "not installed by this tool" in results["hooks_registered"].detail
    assert not results["hook_commands_executable"].ok
    assert "not installed by this tool" in results["hook_commands_executable"].detail
    assert results["codex_hook_trust"].ok


def test_no_journal_mcp_check_says_not_installed(health_home):
    result = health.run(["mcp_reachable"])[0]
    assert not result.ok and "not installed by this tool" in result.detail


# --- Live callers: the real SessionStart hook and the real session card ----------------------


@pytest.fixture
def real_health_start(health_home, git_project, fake_spaces, monkeypatch):
    """The SessionStart hook with every later part stubbed except the real health module."""
    monkeypatch.setattr(retrieval, "reset_shown", lambda *args, **kwargs: None, raising=False)
    monkeypatch.setattr(retrieval, "context_paused", lambda root: False, raising=False)
    monkeypatch.setattr(retrieval, "code_graph_pointer", lambda root: None, raising=False)
    monkeypatch.setattr(knowledge, "write_profile", lambda engine, project: None)
    assert sys.modules.get("project_context.health") is health
    engine, root, _ = git_project

    def start() -> dict:
        payload = {"hook_event_name": "SessionStart", "session_id": "s", "cwd": str(root)}
        return handle_hook(engine, "claude-code", {**payload, "source": "startup"})

    return start


def test_session_start_runs_real_health_and_the_card_shows_failures(health_home, real_health_start):
    _install(health_home)
    settings = health_home / ".claude/settings.json"
    data = json.loads(settings.read_text())
    del data["hooks"]["Stop"]
    settings.write_text(json.dumps(data))
    out = real_health_start()
    card = out["hookSpecificOutput"]["additionalContext"]
    assert "unavailable" not in json.dumps(out)
    assert "Health problems: hooks_registered: missing: claude-code:Stop" in card
    status = health.load_status()
    assert status is not None and status["checked_at"]
    mcp = next(item for item in status["checks"] if item["name"] == "mcp_reachable")
    assert mcp["detail"] == health.SKIPPED


def test_session_start_with_a_healthy_install_shows_no_health_line(health_home, real_health_start):
    _install(health_home)
    out = real_health_start()
    assert "unavailable" not in json.dumps(out)
    assert "Health problems" not in out["hookSpecificOutput"]["additionalContext"]
    assert not health.is_stale()


# --- Task 51: project and space health checks ------------------------------------------------
# The brief's `_doctor(...) == 1` lines need the Task 52 doctor; until then the same failures
# are asserted through health.run, which is what the doctor will report.


def _project(home: Path, name: str = "app", parent: Path | None = None):
    from project_context.engine import Engine

    root = (parent or home / "code") / name
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    engine = Engine()
    return engine, engine.register(root)["project_id"], root


def _commit(git, root: Path, message: str) -> None:
    """Commit everything through the shared `git` fixture (Task 30), which fixes the identity."""
    git(root, "add", "-A")
    git(root, "commit", "-qm", message)


def _company(home: Path, ident: str = "acme") -> Path:
    from project_context import space_layout

    root = home / "Work" / ident.capitalize()
    root.mkdir(parents=True)
    (root / space_layout.MARKER).write_text(
        space_layout.marker_text(ident, ident.capitalize(), "company")
    )
    return root


def _fails(name: str) -> health.CheckResult:
    result = health.run([name])[0]
    assert not result.ok, result
    return result


def test_memory_map_freshness(health_home):
    from project_context.routing import publish_context

    engine, project, _ = _project(health_home)
    assert _fails("memory_map_freshness").detail == "stale context map in 1 project(s)"
    publish_context(engine, project)
    assert health.run(["memory_map_freshness"])[0].ok


def test_code_graph_freshness(health_home, git):
    from project_context import git_tools

    _, _, root = _project(health_home)
    assert health.run(["code_graph_freshness"])[0].detail == "no code graphs"
    (root / "a.py").write_text("a = 1\n")
    _commit(git, root, "one")
    head = git_tools.head_sha(root)
    graph = root / ".ua/knowledge-graph.json"
    graph.parent.mkdir()
    graph.write_text(json.dumps({"version": "1", "project": {"gitCommitHash": head}, "nodes": []}))
    assert health.run(["code_graph_freshness"])[0].ok
    for index in range(health.CODE_GRAPH_STALE_FILES):
        (root / f"m{index}.py").write_text("x = 1\n")
    _commit(git, root, "many")
    assert "/understand" in _fails("code_graph_freshness").fix
    graph.write_text(json.dumps({"version": "1", "nodes": []}))
    assert "commit unknown" in _fails("code_graph_freshness").detail


def test_rule_budget(health_home, monkeypatch):
    from project_context import rules_budget

    assert health.run(["rule_budget"])[0].detail == "no always-loaded rules installed"
    rules = health_home / ".claude/rules"
    rules.mkdir()
    (rules / "a.md").write_text("rule\n")
    assert health.run(["rule_budget"])[0].ok
    monkeypatch.setattr(rules_budget, "measure", lambda paths: rules_budget.WARN_BYTES)
    warned = health.run(["rule_budget"])[0]
    assert warned.ok and "warn" in warned.detail and warned.fix
    monkeypatch.setattr(rules_budget, "measure", lambda paths: rules_budget.FAIL_BYTES + 1)
    _fails("rule_budget")


def test_quarantined_secrets(health_home, monkeypatch):
    from project_context import ingest

    _project(health_home)
    assert health.run(["quarantined_secrets"])[0].ok  # the real read-only count
    monkeypatch.setattr(ingest, "quarantine_count", lambda engine, project: 0)
    assert health.run(["quarantined_secrets"])[0].ok
    monkeypatch.setattr(ingest, "quarantine_count", lambda engine, project: 2)
    assert "2 quarantined chunk(s)" in _fails("quarantined_secrets").detail


def test_quarantined_secrets_counts_real_quarantined_events(health_home):
    engine, project, _ = _project(health_home)
    engine.record_event(project, {"body": "plain note", "source": "test", "source_id": "n1"})
    with engine.connect(project) as db:  # mark it as a quarantined event, as ingest would
        db.execute("UPDATE events SET quarantined=1")
    result = _fails("quarantined_secrets")
    assert "1 quarantined chunk(s) in 1 project(s)" in result.detail


def test_wall_settings(health_home):
    assert "walls are inactive" in health.run(["wall_settings"])[0].detail
    root = _company(health_home)
    assert "1 company space(s)" in _fails("wall_settings").detail
    (root / ".claude").mkdir()
    (root / ".claude/settings.json").write_text(
        json.dumps(
            {
                "permissions": {
                    "blockReadsOutsideWorkingDirectories": True,
                    "blockWritesOutsideWorkingDirectories": True,
                }
            }
        )
    )
    (root / ".codex").mkdir()
    (root / ".codex/config.toml").write_text('profile = "acme"\n')
    assert health.run(["wall_settings"])[0].ok
    inner = root / "app/sub"
    inner.mkdir(parents=True)
    (inner / ".company").write_text('id = "inner"\n')
    result = health.run(["wall_settings"])[0]
    assert result.ok and "nested" in result.detail


def test_cabinets(health_home, monkeypatch):
    assert health.run(["cabinets"])[0].detail == "no company spaces"
    root = _company(health_home)
    monkeypatch.setattr(
        health.shutil,
        "which",
        lambda name: "/opt/homebrew/bin/direnv" if name == "direnv" else None,
    )
    _fails("cabinets")
    (root / ".envrc").write_text(
        "export CLAUDE_CONFIG_DIR=$HOME/.claude-spaces/acme\nexport CODEX_HOME=$HOME/.codex-spaces/acme\n"
    )
    for base in (".claude-spaces", ".codex-spaces"):
        (health_home / base / "acme").mkdir(parents=True)
    assert health.run(["cabinets"])[0].ok
    monkeypatch.setattr(health.shutil, "which", lambda name: None)
    assert "direnv" in _fails("cabinets").detail


def test_extraction_backlog(health_home, monkeypatch):
    _project(health_home)
    assert health.run(["extraction_backlog"])[0].ok
    monkeypatch.setattr(
        health, "_pending_chunks", lambda engine, project: health.EXTRACTION_BACKLOG_LIMIT + 1
    )
    assert "1 project(s)" in _fails("extraction_backlog").detail


def test_records_index_compares_fts_rows_with_records(health_home):
    engine, project, _ = _project(health_home)
    assert health.run(["records_index"])[0].ok
    event = engine.record_event(project, {"body": "We use SQLite", "source": "t", "source_id": "e"})
    engine.record_decision(project, "Use SQLite", [event["event_id"]])
    assert health.run(["records_index"])[0].ok
    with engine.connect(project) as db:
        db.execute("INSERT INTO records_fts(record_id,title,body) VALUES('stray','t','b')")
    result = _fails("records_index")
    assert result.detail == "records_fts out of step with records in 1 project(s)"
    # Same row counts, wrong rows: one record unindexed plus one orphan still fails.
    with engine.connect(project) as db:
        db.execute("DELETE FROM records_fts WHERE record_id<>'stray'")
        assert (
            db.execute("SELECT COUNT(*) FROM records_fts").fetchone()[0]
            == db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        )
    _fails("records_index")


def _store_snapshot(root: Path) -> dict:
    import sqlite3

    store = root / ".project-memory/memory.sqlite"
    files = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*")
        if not path.name.endswith("-shm")  # SQLite shared memory, not data
    )
    with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True) as db:
        dump = list(db.iterdump())
    return {
        "bytes": store.read_bytes(),
        "mtime": store.stat().st_mtime_ns,
        "files": files,
        "dump": dump,
    }


def test_run_never_writes_creates_or_migrates_project_stores(health_home, git):
    engine, project, root = _project(health_home)
    engine.record_event(project, {"body": "a note", "source": "test", "source_id": "n1"})
    (root / "a.py").write_text("a = 1\n")
    _commit(git, root, "one")
    before = _store_snapshot(root)
    health.run(network=False)
    assert _store_snapshot(root) == before


def test_an_older_store_is_reported_not_migrated(health_home):
    import sqlite3

    engine, project, root = _project(health_home)
    store = root / ".project-memory/memory.sqlite"
    with engine.connect(project) as db:
        db.execute(
            "DELETE FROM schema_migrations WHERE version=(SELECT MAX(version) FROM schema_migrations)"
        )
    before = _store_snapshot(root)
    results = {result.name: result for result in health.run(network=False)}
    # An older store is upgraded by its next normal use: a note, never a card failure.
    assert results["memory_map_freshness"].ok
    assert "stores at an older schema version: 1" in results["memory_map_freshness"].detail
    for name in ("quarantined_secrets", "extraction_backlog", "records_index"):
        assert "not checked: stores at an older schema version: 1" in results[name].detail
    assert _store_snapshot(root) == before
    with sqlite3.connect(store.as_uri() + "?mode=ro", uri=True) as db:
        version = db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    from project_context import storage

    assert (version or 0) < storage.SCHEMA_VERSION  # still not upgraded


def test_a_missing_store_is_reported_not_created(health_home):
    import shutil as shell

    _, _, root = _project(health_home)
    shell.rmtree(root / ".project-memory")
    result = _fails("memory_map_freshness")
    assert "missing stores: 1" in result.detail
    assert not (root / ".project-memory").exists()


def test_results_status_and_card_never_cross_a_wall(health_home, git, monkeypatch):
    """Two walled company spaces plus personal: health output names no project or path."""
    from project_context import ingest

    secret_names, secret_paths = [], []
    for ident, project_name in (("acme", "zebrafinch-ledger"), ("beta", "okapi-payroll")):
        space = _company(health_home, ident)
        _, _, root = _project(health_home, project_name, parent=space)
        (root / "a.py").write_text("a = 1\n")
        _commit(git, root, "one")
        graph = root / ".ua/knowledge-graph.json"
        graph.parent.mkdir()
        graph.write_text(json.dumps({"project": {"gitCommitHash": "0" * 40}, "nodes": []}))
        (space / "inner/deep").mkdir(parents=True)
        (space / "inner/deep/.company").write_text('id = "nested"\n')
        secret_names += [project_name, ident]
        secret_paths += [str(root), str(space)]
    _, _, personal = _project(health_home, "heron-diary")
    secret_names.append("heron-diary")
    secret_paths.append(str(personal))
    monkeypatch.setattr(ingest, "quarantine_count", lambda engine, project: 3)
    monkeypatch.setattr(health, "_pending_chunks", lambda engine, project: 10_000)
    monkeypatch.setattr(health.shutil, "which", lambda name: None)
    results = health.run(network=False)
    failing = {result.name for result in results if not result.ok}
    assert {
        "memory_map_freshness",
        "code_graph_freshness",
        "quarantined_secrets",
        "wall_settings",
        "cabinets",
        "extraction_backlog",
    } <= failing
    health.write_status(results)
    outputs = [json.dumps([vars(result) for result in results])]
    outputs.append(health.status_path().read_text())
    outputs.append("\n".join(health.failures_for_card()))
    for text in outputs:
        for value in secret_names + secret_paths:
            assert value not in text, value
        # No total that says how many projects or spaces exist elsewhere.
        assert not re.search(r"\d+ of \d+", text), text
    for result in results:
        if result.ok:
            assert not re.search(
                r"\d+ (company )?(project|space|cabinet|code graph)", result.detail
            )


def test_ok_details_carry_no_totals(health_home, git):
    for index in range(3):
        _project(health_home, f"p{index}")
    for result in health.run(network=False):
        if result.ok:
            # The only number allowed is a fixed limit, never a count of projects or spaces.
            detail = result.detail.replace(str(health.EXTRACTION_BACKLOG_LIMIT), "LIMIT")
            assert not re.search(r"\d", detail), result


# --- Task 50 carry-forward: an offline run never vouches for the network checks ---------------


def test_offline_run_stores_skipped_network_checks_as_skipped(health_home, monkeypatch):
    _install(health_home)
    offline = {result.name: result for result in health.run(network=False)}
    for name in health.NETWORK_CHECKS:
        assert offline[name].skipped and not offline[name].ok
    health.write_status(list(offline.values()))
    status = health.load_status()
    assert status is not None and status["checked_at"] and status.get("network_checked_at") is None
    assert status["ok"] is True  # skipped checks neither pass nor fail the summary
    assert not health.is_stale()
    assert health.failures_for_card() == []

    monkeypatch.setattr(health, "_mcp_initialize", lambda command: False)
    health.write_status(health.run())
    status = health.load_status()
    assert status is not None and status["network_checked_at"]
    network_time = status["network_checked_at"]
    assert any(line.startswith("mcp_reachable:") for line in health.failures_for_card())

    health.write_status(health.run(network=False))
    status = health.load_status()
    assert status is not None and status["network_checked_at"] == network_time
    mcp = next(item for item in status["checks"] if item["name"] == "mcp_reachable")
    assert mcp["ok"] is False and mcp["detail"] != health.SKIPPED  # the last real result


def test_a_legacy_skipped_entry_loads_as_skipped(health_home):
    path = health.status_path()
    path.parent.mkdir(mode=0o700)
    legacy = {"name": "mcp_reachable", "ok": True, "detail": health.SKIPPED, "fix": ""}
    path.write_text(json.dumps({"version": 1, "checked_at": None, "checks": [legacy]}))
    status = health.load_status()
    assert status is not None
    assert status["checks"][0]["skipped"] is True and status["checks"][0]["ok"] is False


# --- Task 51 fix round 1 ---------------------------------------------------------------------


def test_a_store_changing_during_the_read_is_retried_then_busy(health_home, monkeypatch):
    from project_context import storage

    _project(health_home)
    ticks = iter(range(10_000))
    monkeypatch.setattr(storage, "store_fingerprint", lambda root: next(ticks))
    result = health.run(["memory_map_freshness"])[0]
    assert result.ok and result.detail.endswith("busy stores: 1"), result
    # Changed during the first read only: the retry reads it.
    sequence = [1, 2, 3, 3]
    monkeypatch.setattr(
        storage, "store_fingerprint", lambda root: sequence.pop(0) if sequence else 3
    )
    assert health.run(["memory_map_freshness"])[0].detail == "stale context map in 1 project(s)"


def test_a_read_error_is_retried_once_then_counted_unreadable(health_home, monkeypatch):
    import sqlite3

    from project_context import ingest

    _project(health_home)
    errors = [sqlite3.DatabaseError("torn")]

    def flaky(engine, project):
        if errors:
            raise errors.pop()
        return 0

    monkeypatch.setattr(ingest, "quarantine_count", flaky)
    assert health.run(["quarantined_secrets"])[0].detail == "no quarantined chunks"

    def broken(engine, project):
        raise sqlite3.DatabaseError("malformed")

    monkeypatch.setattr(ingest, "quarantine_count", broken)
    assert "not checked: unreadable stores: 1" in health.run(["quarantined_secrets"])[0].detail


def test_an_unreadable_store_is_never_called_another_schema(health_home):
    _, _, root = _project(health_home)
    store = root / ".project-memory/memory.sqlite"
    for sidecar in ("-wal", "-shm"):
        Path(f"{store}{sidecar}").unlink(missing_ok=True)
    store.write_bytes(b"not a database" * 100)
    result = _fails("memory_map_freshness")
    assert result.detail == "unreadable stores: 1" and "schema" not in result.detail


def test_a_newer_store_fails_without_promising_an_upgrade(health_home):
    from project_context import storage

    engine, project, _ = _project(health_home)
    with engine.connect(project) as db:
        db.execute(
            "INSERT INTO schema_migrations VALUES(?,datetime('now'))", (storage.SCHEMA_VERSION + 1,)
        )
    result = _fails("memory_map_freshness")
    assert "stores at a newer schema version: 1" in result.detail
    assert "upgraded" not in result.fix and "Update project-context" in result.fix


def test_one_bad_store_does_not_abort_the_check(health_home):
    bad, project, _ = _project(health_home, "bad")
    _project(health_home, "good")
    with bad.connect(project) as db:
        db.execute("DELETE FROM metadata WHERE key='revision'")  # store_status: TypeError
    result = _fails("memory_map_freshness")
    assert result.detail == "stale context map in 1 project(s); unreadable stores: 1"


def test_run_deadline_skips_unreached_checks_and_keeps_real_results(health_home, monkeypatch):
    import time

    health.write_status([health.CheckResult(n, True, "fine") for n in health.CHECKS])
    status = health.load_status()
    assert status is not None
    checked_at = status["checked_at"]

    def slow() -> health.CheckResult:
        time.sleep(0.2)
        return health.CheckResult("hooks_registered", False, "slow but real")

    monkeypatch.setitem(health.CHECKS, "hooks_registered", slow)
    results = health.run(network=False, deadline=0.05)
    assert results[0].detail == "slow but real"
    for result in results[1:]:
        assert result.skipped and not result.ok
        assert result.detail in (health.SKIPPED, health.DEADLINE_SKIPPED)
    health.write_status(results)
    status = health.load_status()
    assert status is not None and status["checked_at"] == checked_at
    details = {item["name"]: item["detail"] for item in status["checks"]}
    assert details["hooks_registered"] == "slow but real"
    assert all(details[name] == "fine" for name in list(health.CHECKS)[1:])
    assert health.failures_for_card() == ["hooks_registered: slow but real"]


def test_the_deadline_also_stops_a_check_between_projects(health_home, monkeypatch):
    import time

    from project_context import ingest

    for index in range(3):
        _project(health_home, f"p{index}")

    def slow(engine, project):
        time.sleep(0.1)
        return 0

    monkeypatch.setattr(ingest, "quarantine_count", slow)
    result = health.run(["quarantined_secrets"], deadline=0.05)[0]
    assert result.skipped and result.detail == health.DEADLINE_SKIPPED
    assert health.run(["quarantined_secrets"], deadline=None)[0].ok


def test_code_graph_diff_skips_head_and_ignores_renames(health_home, git, monkeypatch):
    from project_context import git_tools

    _, _, root = _project(health_home)
    (root / "a.py").write_text("a = 1\n")
    _commit(git, root, "one")
    head = git_tools.head_sha(root)
    graph = root / ".ua/knowledge-graph.json"
    graph.parent.mkdir()
    graph.write_text(json.dumps({"project": {"gitCommitHash": head}, "nodes": []}))
    calls: list[tuple[str, ...]] = []
    real = git_tools.run

    def recording(path, *args, **kwargs):
        calls.append(args)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(git_tools, "run", recording)
    assert health.run(["code_graph_freshness"])[0].ok
    assert not any("diff" in args for args in calls)
    (root / "b.py").write_text("b = 1\n")
    _commit(git, root, "two")
    calls.clear()
    assert health.run(["code_graph_freshness"])[0].ok
    diffs = [args for args in calls if "diff" in args]
    assert len(diffs) == 1 and "--no-renames" in diffs[0]


def test_one_registry_snapshot_per_run(health_home, monkeypatch):
    from project_context.engine import Engine

    _project(health_home)
    calls = []
    real = Engine.projects

    def counted(self):
        calls.append(1)
        return real(self)

    monkeypatch.setattr(Engine, "projects", counted)
    health.run(network=False)
    assert len(calls) == 1


def test_memory_map_reads_only_the_context_graph_tail(health_home, monkeypatch):
    from project_context import engine as engine_module
    from project_context.routing import publish_context

    engine, project, root = _project(health_home)
    publish_context(engine, project)
    revision = engine.get_project_status(project)["revision"]
    graph = root / ".project-memory/context/.ua/knowledge-graph.json"
    graph.parent.mkdir(parents=True, exist_ok=True)
    nodes = [{"id": f"n{i}", "label": "x" * 50} for i in range(40_000)]  # several MiB

    def write(value: object) -> None:
        provenance = {"project_id": project, "revision": value, "scripts": {}, "semantic": False}
        graph.write_text(json.dumps({"nodes": nodes, "contextProvenance": provenance}, indent=2))

    write(revision)
    assert graph.stat().st_size > 2 * engine_module.CONTEXT_GRAPH_TAIL_BYTES
    real_loads = json.loads

    def bounded(text, *args, **kwargs):
        assert len(text) <= engine_module.CONTEXT_GRAPH_TAIL_BYTES, "parsed the whole graph"
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(engine_module.json, "loads", bounded)
    assert health.run(["memory_map_freshness"])[0].ok
    write(revision + 1)
    assert _fails("memory_map_freshness").detail == "stale context map in 1 project(s)"


# --- Task 51 fix round 2 ---------------------------------------------------------------------


def test_a_store_without_a_migrations_table_is_older_not_unreadable(health_home):
    from project_context import storage

    engine, project, root = _project(health_home)
    with engine.connect(project) as db:
        db.execute("DROP TABLE schema_migrations")
    before = _store_snapshot(root)
    result = health.run(["memory_map_freshness"])[0]
    assert result.ok, result
    assert "stores at an older schema version: 1" in result.detail
    assert "unreadable" not in result.detail
    assert storage._stored_version(root / ".project-memory/memory.sqlite") == 0
    assert _store_snapshot(root) == before


def test_busy_and_older_stores_have_their_own_note(health_home, monkeypatch):
    from project_context import storage

    _project(health_home)
    ticks = iter(range(10_000))
    monkeypatch.setattr(storage, "store_fingerprint", lambda root: next(ticks))
    detail = health.run(["quarantined_secrets"])[0].detail
    assert detail == "no quarantined chunks; not checked: busy stores: 1"


def test_an_unusable_context_graph_is_a_note(health_home):
    from project_context.routing import publish_context

    engine, project, root = _project(health_home)
    publish_context(engine, project)
    graph = root / ".project-memory/context/.ua/knowledge-graph.json"
    graph.parent.mkdir(parents=True, exist_ok=True)
    graph.write_text(json.dumps({"nodes": [{"id": "x" * 100}] * 2000}))  # no provenance
    result = health.run(["memory_map_freshness"])[0]
    assert result.ok and result.detail.endswith("unusable context graph in 1 project(s)")


def test_deadline_skipped_starts_still_attempt_health_at_most_hourly(
    health_home, real_health_start, monkeypatch
):
    """checked_at never moves while the deadline skips checks, so is_stale stays True; the
    SessionStart attempt guard (per project store, its own timestamp) still limits runs."""
    calls = []

    def run(names=None, network=True, deadline=health.DEFAULT_DEADLINE_SECONDS):
        calls.append(network)
        return [
            health.CheckResult(n, False, health.DEADLINE_SKIPPED, skipped=True)
            for n in health.CHECKS
        ]

    monkeypatch.setattr(health, "run", run)
    for _ in range(3):
        real_health_start()
        assert health.is_stale()
    assert calls == [False]


# --- Task 56: checksums and the LaunchAgent -----------------------------------------------------

REPO = Path(__file__).resolve().parents[3]
INSTALLER = REPO / "scripts/install-environment.py"


def _journal_update(home: Path, **fields) -> None:
    path = home / health.JOURNAL_NAME
    data = json.loads(path.read_text()) if path.exists() else {}
    data.update(fields)
    path.write_text(json.dumps(data))


@pytest.fixture
def no_real_launchctl(monkeypatch):
    """Fail any spawn of the real launchctl; the conftest stub variable must answer instead."""
    reached: list = []
    real_run = subprocess.run

    def guarded_run(command, *args, **kwargs):
        argv = command if isinstance(command, list | tuple) else shlex.split(str(command))
        if argv and os.path.basename(str(argv[0])) == "launchctl":
            reached.append(list(argv))
            raise AssertionError("a test reached the real launchctl: " + repr(argv))
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", guarded_run)
    yield
    assert reached == []


def _fake_installer(**attributes) -> types.SimpleNamespace:
    real = _load_installer()
    base = {"DRIFT_CLASSES": real.DRIFT_CLASSES, "INFO_DRIFT": real.INFO_DRIFT}
    return types.SimpleNamespace(**{**base, **attributes})


def test_checksums_use_the_installer_manifest(health_home):
    assert _doctor("checksums") == 1  # no manifest yet
    plist = health_home / "agent.plist"
    plist.write_bytes(b"one")
    entry = {"kind": "file", "sha256": hashlib.sha256(b"one").hexdigest()}
    _journal_update(health_home, installer=str(INSTALLER), manifest={"shared": {str(plist): entry}})
    assert health.run(["checksums"])[0].ok
    plist.write_bytes(b"two")
    result = health.run(["checksums"])[0]
    assert not result.ok and "user-edited" in result.detail
    plist.unlink()
    assert "missing" in health.run(["checksums"])[0].detail


def test_checksum_paths_reach_the_doctor_but_never_the_status_file_or_card(health_home, capsys):
    plist = health_home / "private-name.plist"
    entry = {"kind": "file", "sha256": "0" * 64}
    _journal_update(health_home, installer=str(INSTALLER), manifest={"shared": {str(plist): entry}})
    result = health.run(["checksums"])[0]
    assert "missing: 1" in result.detail and "private-name" not in result.detail
    assert "private-name" not in result.fix
    assert result.paths == ["missing: ~/private-name.plist"]
    assert _doctor("checksums") == 1
    out = json.loads(capsys.readouterr().out)
    assert out["health"]["checks"][0]["paths"] == ["missing: ~/private-name.plist"]
    assert "private-name" not in health.status_path().read_text()
    card = "\n".join(health.failures_for_card())
    assert card.startswith("checksums: ") and "private-name" not in card


def test_checksum_paths_are_redacted(health_home, monkeypatch):
    token = "ghp_" + "A1b2C3d4" * 5
    fake = _fake_installer(
        manifest_drift=lambda journal: [{"path": f"/x/{token}", "drift": "missing"}]
    )
    _journal_update(health_home, installer="/fake/install-environment.py", manifest={"shared": {}})
    monkeypatch.setattr(health, "_load_installer", lambda path: fake)
    result = health.run(["checksums"])[0]
    assert not result.ok and result.paths and token not in json.dumps(result.paths)


def test_source_changed_is_informational(health_home, monkeypatch):
    fake = _fake_installer(
        manifest_drift=lambda journal: [{"path": "/x", "drift": "source-changed"}]
    )
    _journal_update(health_home, installer="/fake/install-environment.py", manifest={"shared": {}})
    monkeypatch.setattr(health, "_load_installer", lambda path: fake)
    result = health.run(["checksums"])[0]
    assert result.ok and "1 source(s) changed" in result.detail
    health.write_status([result])
    assert health.failures_for_card() == []


def test_every_non_informational_drift_class_fails(health_home, monkeypatch):
    real = _load_installer()
    failing = [kind for kind in real.DRIFT_CLASSES if kind not in real.INFO_DRIFT]
    assert {"unreadable", "owned-removed", "missing", "user-edited"} <= set(failing)
    assert {"dangling", "retargeted", "replaced-by-file"} <= set(failing)
    _journal_update(health_home, installer="/fake/install-environment.py", manifest={"shared": {}})
    for kind in failing:
        fake = _fake_installer(
            manifest_drift=lambda journal, kind=kind: [{"path": "/x", "drift": kind}]
        )
        monkeypatch.setattr(health, "_load_installer", lambda path, fake=fake: fake)
        result = health.run(["checksums"])[0]
        assert not result.ok and f"{kind}: 1" in result.detail, kind


def test_a_manifest_error_fails_with_group_and_type_only(health_home):
    _journal_update(
        health_home,
        installer=str(INSTALLER),
        manifest={"shared": {}},
        manifest_error={"codex": "KeyError"},
    )
    result = health.run(["checksums"])[0]
    assert not result.ok and "codex (KeyError)" in result.detail
    # A failed install that recorded no manifest at all still names the error.
    _journal_update(health_home, manifest=None, manifest_error={"all": "OSError"})
    result = health.run(["checksums"])[0]
    assert not result.ok and "all (OSError)" in result.detail


def test_launch_agent_is_a_network_check_and_never_runs_at_session_start(health_home, monkeypatch):
    assert "launch_agent" in health.NETWORK_CHECKS
    assert "checksums" not in health.NETWORK_CHECKS

    def forbidden(path):
        raise AssertionError("installer loaded for a skipped check")

    monkeypatch.setattr(health, "_load_installer", forbidden)
    result = health.run(["launch_agent"], network=False)[0]
    assert result.skipped and result.detail == health.SKIPPED


def test_launch_agent_not_applicable_off_macos(health_home, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    result = health.run(["launch_agent"])[0]
    assert result.ok and "not applicable" in result.detail


def _install_agent(home: Path, installer: str = "/fake/install-environment.py") -> Path:
    plist = home / "Library/LaunchAgents/com.project-context.health.plist"
    plist.parent.mkdir(parents=True, exist_ok=True)
    plist.write_bytes(b"<plist/>")
    _journal_update(
        home,
        installer=installer,
        launch_agent={"label": "com.project-context.health", "path": str(plist), "sha256": "x"},
    )
    return plist


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgents are macOS only")
def test_launch_agent_states(health_home, monkeypatch, no_real_launchctl):
    assert _doctor("launch_agent") == 1  # not installed
    plist = _install_agent(health_home)
    state = {"disabled": False, "state": "loaded"}
    fake = _fake_installer(
        launch_agent_disabled=lambda label: state["disabled"],
        launch_agent_state=lambda label: state["state"],
    )
    monkeypatch.setattr(health, "_load_installer", lambda path: fake)
    assert health.run(["launch_agent"])[0].ok
    state["state"] = "not-loaded"
    result = health.run(["launch_agent"])[0]
    assert not result.ok and "not loaded" in result.detail and "./setup.sh" in result.fix
    state["state"] = "unknown"
    result = health.run(["launch_agent"])[0]
    assert result.ok and "unknown" in result.detail
    # The user turned it off: a note, never a failure, and never on the card.
    state.update(disabled=True, state="not-loaded")
    result = health.run(["launch_agent"])[0]
    assert result.ok and "System Settings" in result.detail and "System Settings" in result.fix
    health.write_status([result])
    assert health.failures_for_card() == []
    # Round 1: staleness is judged by the offline daily_run_overdue check, never here. This
    # check runs only in full runs, so an old network_checked_at describes the gap before it.
    state.update(disabled=False, state="loaded")
    _stored_full_run(hours_ago=60)
    assert health.run(["launch_agent"])[0].ok
    plist.unlink()
    result = health.run(["launch_agent"])[0]
    assert not result.ok and "plist missing" in result.detail and str(plist) not in result.detail


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgents are macOS only")
def test_launch_agent_uses_the_real_installer_through_the_stub(
    health_home, monkeypatch, no_real_launchctl
):
    stub = Path(os.environ["PROJECT_CONTEXT_LAUNCHCTL_STUB"])
    _install_agent(health_home, str(INSTALLER))
    result = health.run(["launch_agent"])[0]
    assert result.ok, result  # the stub answers 0: loaded
    calls = stub.read_text().splitlines()
    assert any(call.startswith("print gui/") for call in calls), calls
    assert any(call.startswith("print-disabled ") for call in calls), calls


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgents are macOS only")
def test_a_bad_launch_agent_label_is_refused(health_home, monkeypatch):
    _install_agent(health_home)
    _journal_update(health_home, launch_agent={"label": "x; rm -rf ~", "path": "/x", "sha256": "x"})
    monkeypatch.setattr(health, "_load_installer", lambda path: pytest.fail("loaded"))
    result = health.run(["launch_agent"])[0]
    assert not result.ok and "label" in result.detail


def _installer_copy(
    tmp_path: Path, content: str | None = None, name: str = "install-environment.py"
):
    folder = tmp_path / "installer"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(content if content is not None else INSTALLER.read_text())
    path.chmod(0o644)
    return path


MARKER_SOURCE = (
    "import pathlib\n"
    "pathlib.Path(__file__).with_name('executed').write_text('yes')\n"
    "INFO_DRIFT = ()\n"
    "def manifest_drift(journal):\n"
    "    return []\n"
)


def _refused(home: Path, installer: Path | str) -> health.CheckResult:
    _journal_update(home, installer=str(installer), manifest={"shared": {}})
    result = health.run(["checksums"])[0]
    assert not result.ok, result
    assert result.detail.startswith("installer not loaded: "), result
    return result


def test_a_valid_installer_copy_loads(health_home, tmp_path):
    path = _installer_copy(tmp_path, MARKER_SOURCE)
    _journal_update(health_home, installer=str(path), manifest={"shared": {}})
    assert health.run(["checksums"])[0].ok
    assert (path.parent / "executed").exists()


def test_installer_refusals(health_home, tmp_path, monkeypatch):
    real = _installer_copy(tmp_path, MARKER_SOURCE)
    executed = real.parent / "executed"
    assert "relative" in _refused(health_home, "scripts/install-environment.py").detail
    assert "name" in _refused(health_home, _installer_copy(tmp_path, MARKER_SOURCE, "x.py")).detail
    assert "missing" in _refused(health_home, tmp_path / "nowhere/install-environment.py").detail
    link_dir = tmp_path / "link"
    link_dir.mkdir()
    (link_dir / "install-environment.py").symlink_to(real)
    assert "symlink" in _refused(health_home, link_dir / "install-environment.py").detail
    folder = tmp_path / "dir/install-environment.py"
    folder.mkdir(parents=True)
    assert "regular file" in _refused(health_home, folder).detail
    fifo = tmp_path / "fifo/install-environment.py"
    fifo.parent.mkdir()
    os.mkfifo(fifo)
    assert "regular file" in _refused(health_home, fifo).detail
    for mode in (0o664, 0o646):
        real.chmod(mode)
        assert "writable" in _refused(health_home, real).detail
    real.chmod(0o644)
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    assert "owned" in _refused(health_home, real).detail
    monkeypatch.setattr(os, "getuid", lambda: uid)
    assert not executed.exists()


def test_an_installer_import_error_is_a_failed_check_with_the_type_only(health_home, tmp_path):
    secret = "ghp_" + "Z9y8X7w6" * 5
    path = _installer_copy(tmp_path, f"raise RuntimeError({secret!r})\n")
    result = _refused(health_home, path)
    assert "RuntimeError" in result.detail and secret not in json.dumps(result.__dict__)
    syntax = _installer_copy(tmp_path, "def broken(:\n")
    assert "SyntaxError" in _refused(health_home, syntax).detail


def test_loading_the_real_installer_writes_nothing_and_starts_no_process(
    health_home, tmp_path, monkeypatch
):
    path = _installer_copy(tmp_path)
    before = sorted(p.name for p in path.parent.iterdir())
    home_before = sorted(str(p) for p in health_home.rglob("*"))
    modules = set(sys.modules)

    def forbidden(*args, **kwargs):
        raise AssertionError("loading the installer started a process")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    module = health._load_installer(path)
    assert callable(module.manifest_drift) and module.INFO_DRIFT
    assert sorted(p.name for p in path.parent.iterdir()) == before  # no __pycache__
    assert sorted(str(p) for p in health_home.rglob("*")) == home_before
    assert set(sys.modules) - modules == set()


def test_the_installer_is_loaded_once_per_run(health_home, monkeypatch):
    calls = []
    fake = _fake_installer(manifest_drift=lambda journal: [])

    def load(path):
        calls.append(path)
        return fake

    _journal_update(health_home, installer="/fake/install-environment.py", manifest={"shared": {}})
    monkeypatch.setattr(health, "_load_installer", load)
    health.run(["checksums", "checksums"])
    assert len(calls) == 1
    health.run(["checksums"])
    assert len(calls) == 2  # a new run loads it again


def test_failures_reach_the_start_card(health_home, tmp_path):
    from project_context import continuity
    from project_context.engine import Engine

    health.write_status(
        [
            health.CheckResult("launch_agent", False, "not loaded", "./setup.sh"),
            health.CheckResult(
                "checksums", False, "drift: missing: 1", "./setup.sh", paths=["missing: ~/x"]
            ),
        ]
    )
    root = tmp_path / "proj"
    root.mkdir()
    engine = Engine(tmp_path / "registry")
    project = engine.register(root)["project_id"]
    card = continuity.session_card(engine, project, "claude-code", "s", "startup")
    assert "launch_agent: not loaded (fix: ./setup.sh)" in card
    assert "checksums: drift: missing: 1" in card and len(card) <= 2000


def test_checksums_cost_fits_the_session_start_deadline(health_home):
    _journal_update(health_home, installer=str(INSTALLER), manifest={"shared": {}})
    start = time.monotonic()
    assert health.run(["checksums"], network=False)[0].ok
    assert time.monotonic() - start < 0.5


# --- Task 56 round 1: staleness is judged offline, never by the full run itself -----------------


def _stored_full_run(hours_ago: float | None) -> None:
    """Set the saved network_checked_at (None: no full run recorded), keeping saved checks."""
    path = health.status_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = health.load_status() or {"checked_at": None, "checks": []}
    data["network_checked_at"] = (
        None if hours_ago is None else (datetime.now(UTC) - timedelta(hours=hours_ago)).isoformat()
    )
    path.write_text(json.dumps(data))


def _agent_installer(monkeypatch, disabled: bool = False) -> None:
    fake = _fake_installer(
        launch_agent_disabled=lambda label: disabled,
        launch_agent_state=lambda label: "loaded",
    )
    monkeypatch.setattr(health, "_load_installer", lambda path: fake)


def _forbid_installer(monkeypatch) -> None:
    def forbidden(path):
        raise AssertionError("an offline check loaded the installer")

    monkeypatch.setattr(health, "_load_installer", forbidden)


def test_daily_run_overdue_is_an_offline_check():
    assert "daily_run_overdue" in health.CHECKS
    assert "daily_run_overdue" not in health.NETWORK_CHECKS


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgents are macOS only")
def test_a_full_run_after_a_long_gap_reports_no_staleness(
    health_home, monkeypatch, no_real_launchctl
):
    _install(health_home)
    _install_agent(health_home, str(INSTALLER))
    _agent_installer(monkeypatch)
    monkeypatch.setattr(health, "_mcp_initialize", lambda command: True)
    _stored_full_run(hours_ago=60)
    results = health.run(deadline=None)  # every check, network on: a full run
    by_name = {result.name: result for result in results}
    assert by_name["launch_agent"].ok, by_name["launch_agent"]
    assert by_name["daily_run_overdue"].ok, by_name["daily_run_overdue"]
    health.write_status(results)
    assert not any(
        line.startswith(("launch_agent", "daily_run_overdue"))
        for line in health.failures_for_card()
    )
    _forbid_installer(monkeypatch)
    assert health.run(["daily_run_overdue"], network=False)[0].ok  # the full run just happened


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgents are macOS only")
def test_an_offline_run_reports_an_overdue_daily_run(health_home, monkeypatch):
    _install_agent(health_home)
    _stored_full_run(hours_ago=60)
    _forbid_installer(monkeypatch)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("process started"))
    result = health.run(["daily_run_overdue"], network=False)[0]
    assert not result.ok and "no full health run since" in result.detail
    assert "launchctl kickstart" in result.fix and "com.project-context.health" in result.fix
    health.write_status([result])
    assert any(line.startswith("daily_run_overdue: ") for line in health.failures_for_card())
    _stored_full_run(hours_ago=2)
    assert health.run(["daily_run_overdue"], network=False)[0].ok


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgents are macOS only")
def test_an_overdue_daily_run_falls_back_to_the_plist_age(health_home, monkeypatch):
    plist = _install_agent(health_home)
    _forbid_installer(monkeypatch)
    assert health.run(["daily_run_overdue"], network=False)[0].ok  # just installed
    old = time.time() - (health.LAUNCH_AGENT_MAX_AGE_HOURS + 12) * 3600
    os.utime(plist, (old, old))
    result = health.run(["daily_run_overdue"], network=False)[0]
    assert not result.ok and "no full health run recorded" in result.detail


@pytest.mark.skipif(sys.platform != "darwin", reason="LaunchAgents are macOS only")
def test_an_overdue_daily_run_of_a_disabled_agent_is_a_note(
    health_home, monkeypatch, no_real_launchctl
):
    _install_agent(health_home)
    _agent_installer(monkeypatch, disabled=True)
    disabled = health.run(["launch_agent"])[0]
    assert disabled.ok and disabled.detail == health.LAUNCH_AGENT_DISABLED
    health.write_status([disabled])
    _stored_full_run(hours_ago=60)
    _forbid_installer(monkeypatch)
    result = health.run(["daily_run_overdue"], network=False)[0]
    assert result.ok and "turned off" in result.detail
    health.write_status([result])
    assert health.failures_for_card() == []


def test_no_daily_agent_installed_passes(health_home, monkeypatch):
    _forbid_installer(monkeypatch)
    _stored_full_run(hours_ago=60)
    result = health.run(["daily_run_overdue"], network=False)[0]
    assert result.ok, result
    monkeypatch.setattr(sys, "platform", "linux")
    _install_agent(health_home)
    assert health.run(["daily_run_overdue"], network=False)[0].ok


# --- Task 56 round 1 minors --------------------------------------------------------------------


def test_a_pre_checksum_install_is_a_note_not_a_failure(health_home):
    _journal_update(health_home, owner=OWNER)
    result = health.run(["checksums"])[0]
    assert result.ok and "no checksums recorded yet" in result.detail
    assert "./setup.sh" in result.detail


@pytest.mark.parametrize("key", ["links", "mcp"])
def test_a_legacy_journal_without_an_owner_is_a_pre_checksum_note(health_home, key):
    """Final fix C8: a journal from before `owner` existed (links/mcp only) is an older
    install, not a missing one."""
    _journal_update(health_home, **{key: {"x": "y"}})
    result = health.run(["checksums"])[0]
    assert result.ok and "no checksums recorded yet" in result.detail


def test_an_empty_journal_still_fails_checksums(health_home):
    assert not health.run(["checksums"])[0].ok


def test_installer_refusal_fixes_match_the_reason(health_home, tmp_path, monkeypatch):
    real = _installer_copy(tmp_path, MARKER_SOURCE)
    real.chmod(0o664)
    writable = _refused(health_home, real)
    assert writable.fix.startswith("chmod go-w ") and "install-environment.py" in writable.fix
    real.chmod(0o644)
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    foreign = _refused(health_home, real)
    assert "another user" in foreign.fix and "./setup.sh" not in foreign.fix
    monkeypatch.setattr(os, "getuid", lambda: uid)
    assert "./setup.sh" in _refused(health_home, tmp_path / "gone/install-environment.py").fix
    broken = _installer_copy(tmp_path, "def broken(:\n")
    assert "./setup.sh" not in _refused(health_home, broken).fix


def test_checksum_card_lines_keep_their_fix(health_home, monkeypatch):
    real = _load_installer()
    failing = [kind for kind in real.DRIFT_CLASSES if kind not in real.INFO_DRIFT]
    drift = [
        {"path": f"/very/long/path/number/{index}/{kind}", "drift": kind}
        for kind in failing
        for index in range(123)
    ] + [{"path": "/s", "drift": "source-changed"}] * 45
    fake = _fake_installer(manifest_drift=lambda journal: drift)
    errors = {f"group-{index}": "KeyError" for index in range(9)}
    _journal_update(
        health_home,
        installer="/fake/install-environment.py",
        manifest={"shared": {}},
        manifest_error=errors,
    )
    monkeypatch.setattr(health, "_load_installer", lambda path: fake)
    result = health.run(["checksums"])[0]
    assert not result.ok
    assert len(result.paths) == len(drift) + len(errors)
    health.write_status([result])
    [line] = health.failures_for_card()
    assert len(line) <= health.CARD_LINE_CHARS and not line.endswith("…"), line
    assert line.endswith(f"(fix: {result.fix})"), line
