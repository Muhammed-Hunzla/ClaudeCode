import hashlib
import json
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from project_context import cli, selftest, space_layout, tool_guard, wall_guard


def _case(expect="deny", reason="secret", event="PreToolUse"):
    return selftest.Case("codex:x", "codex", {"hook_event_name": event}, expect, reason)


def test_judge_flags_fail_open_bad_shape_slowness_and_leaks():
    case = _case()
    allowed = selftest._judge(case, 0, "{}", 0.1)
    assert not allowed.ok and "fail open" in allowed.detail
    denied = json.dumps(tool_guard.deny("Blocked: looks like a secret"))
    assert selftest._judge(case, 0, denied, 0.1).ok
    assert not selftest._judge(case, 0, denied, selftest.LIMITS["PreToolUse"] + 1).ok
    assert not selftest._judge(case, 1, denied, 0.1).ok
    assert not selftest._judge(case, None, "", 15).ok
    assert not selftest._judge(case, 0, "not json", 0.1).ok
    other = json.dumps(tool_guard.deny("Blocked: reuse map missing"))
    assert "another reason" in selftest._judge(case, 0, other, 0.1).detail
    leaky = json.dumps(tool_guard.deny("secret " + selftest.FAKE_KEY))
    assert not selftest._judge(case, 0, leaky, 0.1).ok
    wrong_event = json.dumps({"hookSpecificOutput": {"hookEventName": "Stop"}})
    assert not selftest._judge(_case("empty", ""), 0, wrong_event, 0.1).ok
    assert not selftest._judge(_case("visible", "", "UserPromptSubmit"), 0, "{}", 0.1).ok


def _context(event, text):
    return json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}})


def test_judge_never_treats_silence_or_empty_output_as_an_answer():
    prompt = _case("visible", "SESSION CARD (", "SessionStart")
    assert selftest.SILENT_EVENTS == frozenset()  # cli.main prints JSON for every hook event
    for event in ("PreToolUse", "SessionStart", "PostCompact", "Stop"):
        silent = selftest._judge(_case("empty", "", event), 0, "", 0.1)
        assert not silent.ok and "printed nothing" in silent.detail
    assert not selftest._judge(prompt, 0, "{}", 0.1).ok
    assert selftest._judge(prompt, 0, _context("SessionStart", "SESSION CARD (startup)"), 0.1).ok
    assert not selftest._judge(prompt, 0, _context("SessionStart", "something else"), 0.1).ok
    # "empty" demands exactly {}: a hook that suddenly answers is a change worth seeing.
    assert selftest._judge(_case("empty", "", "PostCompact"), 0, "{}\n", 0.1).ok
    message = json.dumps({"systemMessage": "x"})
    assert not selftest._judge(_case("empty", "", "PostCompact"), 0, message, 0.1).ok


def test_judge_visible_checks_the_field_the_event_uses():
    prompt = _case("visible", "unavailable", "UserPromptSubmit")
    as_message = json.dumps({"systemMessage": "Project context unavailable"})
    assert not selftest._judge(prompt, 0, as_message, 0.1).ok
    good = _context("UserPromptSubmit", "Project context unavailable (X)")
    assert selftest._judge(prompt, 0, good, 0.1).ok
    post = _case("visible", "unavailable", "PostToolUse")
    assert selftest._judge(post, 0, as_message, 0.1).ok
    assert not selftest._judge(post, 0, _context("PostToolUse", "unavailable"), 0.1).ok


def test_judge_block_needs_the_stop_decision_and_phrase():
    stop = _case("block", "PROJECT_CONTEXT_EXTRACTION_CONTINUE", "Stop")
    good = json.dumps({"decision": "block", "reason": "PROJECT_CONTEXT_EXTRACTION_CONTINUE: x"})
    assert selftest._judge(stop, 0, good, 0.1).ok
    assert not selftest._judge(stop, 0, "{}", 0.1).ok
    other = json.dumps({"decision": "block", "reason": "verify failed"})
    assert not selftest._judge(stop, 0, other, 0.1).ok


def test_wall_cases_need_the_wall_message_not_any_denial():
    expected = selftest._wall_reason("personal", "acme")
    case = _case("deny", expected)
    unavailable = json.dumps(
        tool_guard.deny("Tool guard unavailable (RuntimeError); personal acme space")
    )
    assert not selftest._judge(case, 0, unavailable, 0.1).ok

    wall = wall_guard.FOREIGN.format(path="/x/private.md", other="personal", own="acme")
    assert selftest._judge(case, 0, json.dumps(tool_guard.deny(wall)), 0.1).ok
    swapped = wall_guard.FOREIGN.format(path="/x", other="acme", own="personal")
    assert not selftest._judge(case, 0, json.dumps(tool_guard.deny(swapped)), 0.1).ok


def test_judge_details_never_hold_the_fake_key():
    case = _case(reason="nothing-matches")
    leaky_reason = json.dumps(tool_guard.deny("Blocked: other " + selftest.FAKE_KEY))
    # The leak check fires first; a reason quoting the key is never echoed into the detail.
    outcome = selftest._judge(case, 0, leaky_reason, 0.1)
    assert not outcome.ok and selftest.FAKE_KEY not in outcome.detail
    unexpected = selftest._judge(_case("allow", ""), 0, leaky_reason, 0.1)
    assert selftest.FAKE_KEY not in unexpected.detail


def test_fake_key_is_not_a_literal_in_the_source():
    source = Path(selftest.__file__).read_text()
    assert selftest.FAKE_KEY not in source


def test_launchctl_stub_name_matches_the_installer():
    import importlib.util

    repo = Path(__file__).resolve().parents[3]
    spec = importlib.util.spec_from_file_location(
        "installer_for_selftest", repo / "scripts/install-environment.py"
    )
    assert spec and spec.loader
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    assert selftest.LAUNCHCTL_STUB_ENV == installer.LAUNCHCTL_STUB_ENV


def test_child_environment_is_built_from_scratch(tmp_path, monkeypatch):
    monkeypatch.setenv("SELFTEST_LEAK_PROBE", "do-not-copy")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", "/somewhere/real")
    env = selftest._child_env(tmp_path)
    assert "SELFTEST_LEAK_PROBE" not in env and "CLAUDE_PROJECT_DIR" not in env
    assert env["HOME"] == str(tmp_path)
    assert env[space_layout.WORK_ROOT_ENV] == str(tmp_path / "Work")
    assert env[selftest.LAUNCHCTL_STUB_ENV].startswith(str(tmp_path))
    assert set(env) <= selftest.CHILD_ENV_KEYS | {"PYTHONPATH"}


def test_a_hanging_case_is_killed_and_reported(tmp_path, monkeypatch):
    """A hook that never answers (with a grandchild holding the pipe) fails within bounds."""
    monkeypatch.setitem(selftest.LIMITS, "PreToolUse", 0.2)
    script = "import subprocess,time; subprocess.Popen(['sleep','30']); time.sleep(30)"
    monkeypatch.setattr(selftest, "_command", lambda case, store: [sys.executable, "-c", script])
    case = selftest.Case("codex:hang", "codex", {"hook_event_name": "PreToolUse"}, "deny", "x")
    start = time.monotonic()
    outcome = selftest._execute(case, tmp_path, tmp_path / "registry")
    assert time.monotonic() - start < 10
    assert not outcome.ok and "timed out" in outcome.detail


def test_selftest_passes_for_both_clients(health_home):
    result = selftest.run()
    failed = [case for case in result["cases"] if not case["ok"]]
    assert result["ok"], failed
    assert result["failed"] == 0 and result["passed"] == len(result["cases"])
    assert result["seconds"] > 0
    names = {case["name"] for case in result["cases"]}
    for client in ("claude-code", "codex"):
        for case in (
            "session-start",
            "prompt",
            "read-inside",
            "secret-write",
            "rm-rf-src",
            "wall-read",
            "wall-dotdot",
            "wall-symlink",
            "wall-edit",
            "wall-cli-elsewhere",
            "wall-cli-project-dir",
            "post-tool",
            "post-compact",
            "stop",
            "personal-to-company",
            "broken-store-secret",
            "broken-store-rm",
            "malformed-input",
            "enrolled-session-start",
            "enrolled-prompt",
            "design-block",
            "design-reply",
            "design-allow",
            "enrolled-post-compact",
            "enrolled-stop",
        ):
            assert f"{client}:{case}" in names
    assert {"codex:wall-patch-relative", "claude-code:wall-glob", "claude-code:wall-grep"} <= names
    assert "setup:register-project" in names
    for guard in ("secret_guard", "command_guard", "wall_guard"):
        assert f"in-process:{guard}-error" in names
    assert selftest.FAKE_KEY not in json.dumps(result)
    assert not (health_home / ".project-context").exists()


# Every hook event except PreToolUse answers {} (the reviewer's vacuity probe).
_SILENCED_HOOKS = (
    "import sys\n"
    "from project_context import cli, hooks\n"
    "real = hooks.handle_hook\n"
    "def handle_hook(engine, client, payload):\n"
    "    if payload.get('hook_event_name') == 'PreToolUse':\n"
    "        return real(engine, client, payload)\n"
    "    return {}\n"
    "hooks.handle_hook = handle_hook\n"
    "sys.exit(cli.main(sys.argv[1:]))\n"
)


def test_selftest_fails_when_non_tool_hooks_answer_nothing(health_home, monkeypatch):
    real = selftest._command

    def silenced(case, store):
        return [sys.executable, "-c", _SILENCED_HOOKS, *real(case, store)[3:]]

    monkeypatch.setattr(selftest, "_command", silenced)
    result = selftest.run()
    failed = {case["name"] for case in result["cases"] if not case["ok"]}
    assert not result["ok"]
    for client in ("claude-code", "codex"):
        for name in ("prompt", "enrolled-session-start", "enrolled-prompt", "enrolled-stop"):
            assert f"{client}:{name}" in failed
        assert f"{client}:enrolled-post-compact" in failed  # the shown set was not reset
        assert f"{client}:secret-write" not in failed  # PreToolUse still runs for real


def test_setup_failure_still_returns_the_result_shape(health_home, monkeypatch, capsys):
    def no_git(home):
        raise FileNotFoundError("git")

    monkeypatch.setattr(selftest, "_layout", no_git)
    result = selftest.run()
    assert set(result) >= {"ok", "passed", "failed", "seconds", "cases"}
    assert not result["ok"] and result["failed"] == 1
    assert (
        result["cases"][0]["name"] == "setup"
        and "FileNotFoundError" in result["cases"][0]["detail"]
    )
    assert cli.main(["selftest"]) == 1
    assert json.loads(capsys.readouterr().out)["cases"][0]["name"] == "setup"


def test_sigterm_and_sighup_still_remove_the_throwaway_home(health_home, monkeypatch):
    for signum in (signal.SIGTERM, signal.SIGHUP):
        seen = []
        before = signal.getsignal(signum)

        def interrupted(home, signum=signum, seen=seen):
            seen.append(home)
            (home / "marker").write_text("x")
            os.kill(os.getpid(), signum)
            time.sleep(5)  # the handler interrupts this sleep
            raise AssertionError("the signal did not interrupt the run")

        monkeypatch.setattr(selftest, "_layout", interrupted)
        with pytest.raises(SystemExit):
            selftest.run()
        assert seen and not seen[0].exists()
        assert signal.getsignal(signum) == before


def _snapshot(root: Path) -> dict[str, tuple]:
    found: dict[str, tuple] = {}
    for folder, dirs, files in os.walk(root, followlinks=False):
        for name in [*dirs, *files]:
            path = Path(folder) / name
            info = path.lstat()
            digest = ""
            if path.is_file() and not path.is_symlink():
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            found[str(path.relative_to(root))] = (
                info.st_mode,
                info.st_size,
                info.st_mtime_ns,
                digest,
            )
    found["."] = (root.stat().st_mtime_ns,)
    return found


def test_selftest_never_touches_the_real_home(tmp_path, monkeypatch):
    home = tmp_path / "real-looking-home"
    for folder in (".claude", ".codex", ".project-context", "Work/Acme/app", "Work/Personal"):
        (home / folder).mkdir(parents=True)
    (home / ".claude/settings.json").write_text('{"hooks": {}}\n')
    (home / ".codex/config.toml").write_text("model = 'x'\n")
    (home / ".project-context/health.json").write_text('{"ok": true}\n')
    (home / ".project-context/config.toml").write_text('work_root = "~/Work"\n')
    (home / "Work/Acme" / space_layout.MARKER).write_text(space_layout.marker_text("acme", "Acme"))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(home / "Work"))
    before = _snapshot(home)
    result = selftest.run()
    assert result["ok"], [case for case in result["cases"] if not case["ok"]]
    assert _snapshot(home) == before


def test_cli_selftest_prints_json_without_opening_a_store(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(
        selftest, "run", lambda: {"ok": True, "passed": 0, "failed": 0, "cases": []}
    )

    def no_engine(*_args, **_kwargs):
        raise AssertionError("selftest must not open the project store")

    monkeypatch.setattr(cli, "Engine", no_engine)
    assert cli.main(["selftest"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
