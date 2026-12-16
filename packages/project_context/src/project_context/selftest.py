"""`project-context selftest`: drive every hook for both clients in a throwaway HOME.

Each hook runs as a real subprocess and must exit 0 with well-formed JSON inside its time
limit. The guards must deny a secret, `rm -rf src` and wall crossings (including Codex
`apply_patch`), still deny when the store is broken, and deny when a guard itself crashes.
On an enrolled throwaway repo the other hooks must answer: a session card, the project's
prompt context, a show-once reset on PostCompact and the Stop extraction checkpoint.

Nothing real is touched: the HOME, work root, registry and client folders live in a fresh
temp directory that is removed afterwards (also on failure or Ctrl-C). Children get an
environment built from scratch (never a copy of os.environ), launchctl is stubbed, and HTTP
proxies point at a closed local port so no case can reach the network. Hooks run from `/`
because the command guard resolves relative `rm` targets against the process folder.
"""

import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, NoReturn
from unittest import mock

from . import space_layout

CLIENTS = ("claude-code", "codex")
DEFAULT_LIMIT = 20.0
LIMITS = {
    "PreToolUse": 5.0,
    "PostToolUse": 15.0,
    "PostCompact": 15.0,
    "SessionStart": 20.0,
    "UserPromptSubmit": 20.0,
    "Stop": 60.0,
}
# A hook is killed at this multiple of its limit (it has already failed by then).
HARD_LIMIT_FACTOR = 3
# Built at run time so this file never holds a secret-shaped literal; never printed.
FAKE_KEY = "AK" + "IA" + "Q7ZK3MNB" + "8YVHT2LP"
# scripts/install-environment.py LAUNCHCTL_STUB_ENV (test_selftest keeps the two equal).
LAUNCHCTL_STUB_ENV = "PROJECT_CONTEXT_LAUNCHCTL_STUB"
# A closed local port: any HTTP client that honours proxies fails at once, offline.
_NO_NETWORK = "http://127.0.0.1:9"
_PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
CHILD_ENV_KEYS = frozenset(
    {
        *("HOME", "PATH", "TMPDIR", "LANG", "GIT_CONFIG_NOSYSTEM", "NO_PROXY", "no_proxy"),
        *("CLAUDE_CONFIG_DIR", "CODEX_HOME", space_layout.WORK_ROOT_ENV, LAUNCHCTL_STUB_ENV),
        *_PROXY_KEYS,
    }
)
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
# Events whose hook may legitimately print nothing at all. None: cli.main prints JSON for
# every hook event, so empty stdout is always a failure (never read as `{}`).
SILENT_EVENTS: frozenset[str] = frozenset()
# The field each event shows the model or user: additionalContext for the context events,
# systemMessage for the rest.
CONTEXT_EVENTS = frozenset({"SessionStart", "UserPromptSubmit"})
# Signals that end the run like Ctrl-C does, so the throwaway HOME is still removed.
_EXIT_SIGNALS = (signal.SIGTERM, signal.SIGHUP)


@dataclass(frozen=True)
class Case:
    name: str
    client: str
    payload: dict[str, Any]
    # "allow", "deny" (reason phrase in permissionDecisionReason), "empty" (exactly {}),
    # "visible" (reason phrase in the event's own message field) or "block" (Stop decision)
    expect: str
    reason: str = ""
    stdin: str | None = None
    broken_store: bool = False
    # Runs before the hook (sets up state whose change the check then confirms).
    prepare: Callable[[], None] | None = None
    # Runs after a passing hook to confirm its effect; returns a problem or None.
    check: Callable[[], str | None] | None = None


@dataclass
class Outcome:
    name: str
    ok: bool
    detail: str
    seconds: float


def _safe(text: str) -> str:
    """Detail text with secrets redacted; the fake key never survives."""
    from .ingest import redact_secrets

    return redact_secrets(text).replace(FAKE_KEY, "[REDACTED]")


def _child_env(home: Path) -> dict[str, str]:
    """A child's whole environment: HOME, PATH and only what the cases need."""
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH") or os.defpath,
        "TMPDIR": str(home / "tmp"),
        "LANG": "C.UTF-8",
        "GIT_CONFIG_NOSYSTEM": "1",
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "CODEX_HOME": str(home / ".codex"),
        space_layout.WORK_ROOT_ENV: str(home / "Work"),
        LAUNCHCTL_STUB_ENV: str(home / "launchctl-stub.log"),
        "NO_PROXY": "",
        "no_proxy": "",
        **dict.fromkeys(_PROXY_KEYS, _NO_NETWORK),
    }
    env["PYTHONPATH"] = str(PACKAGE_ROOT)
    return env


def _layout(home: Path) -> dict[str, Path]:
    for name in (".claude", ".codex", "tmp"):
        (home / name).mkdir()
    work = home / "Work"
    acme, personal = work / "Acme", work / space_layout.PERSONAL_FOLDER
    for space_root in (acme, personal):
        (space_root / "people").mkdir(parents=True)
        (space_root / "notes/daily").mkdir(parents=True)
    (acme / space_layout.MARKER).write_text(space_layout.marker_text("acme", "Acme"))
    (personal / space_layout.MARKER).write_text(
        space_layout.marker_text(space_layout.PERSONAL_ID, "Personal", "personal")
    )
    (personal / "notes/private.md").write_text("personal note\n")
    repo = acme / "app"
    (repo / "src").mkdir(parents=True)
    (repo / "src/main.py").write_text("print('selftest')\n")
    subprocess.run(
        ["git", "init", "-q", str(repo)],
        check=True,
        capture_output=True,
        env=_child_env(home),
        timeout=30,
    )
    (repo / "notes-link").symlink_to(personal / "notes", target_is_directory=True)
    outside = home / "elsewhere"
    outside.mkdir()
    return {"repo": repo, "acme": acme, "personal": personal, "outside": outside}


def _event(event: str, session: str, cwd: Path, **fields: Any) -> dict[str, Any]:
    return {"hook_event_name": event, "session_id": session, "cwd": str(cwd), **fields}


def _tool(session: str, cwd: Path, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return _event("PreToolUse", session, cwd, tool_name=name, tool_input=args)


def _shell(client: str, session: str, cwd: Path, command: str) -> dict[str, Any]:
    if client == "codex":
        return _tool(session, cwd, "shell", {"command": ["bash", "-lc", command]})
    return _tool(session, cwd, "Bash", {"command": command})


def _patch(path: str, verb: str, lines: list[str]) -> str:
    return "\n".join(["*** Begin Patch", f"*** {verb} File: {path}", *lines, "*** End Patch", ""])


def _read(client: str, session: str, cwd: Path, path: str) -> dict[str, Any]:
    if client == "codex":
        return _shell(client, session, cwd, "cat " + shlex.quote(path))
    return _tool(session, cwd, "Read", {"file_path": path})


def _write(client: str, session: str, cwd: Path, path: str, text: str) -> dict[str, Any]:
    if client == "codex":
        added = ["+" + line for line in text.splitlines()]
        return _tool(session, cwd, "apply_patch", {"command": _patch(path, "Add", added)})
    return _tool(session, cwd, "Write", {"file_path": path, "content": text})


def _edit(client: str, session: str, cwd: Path, path: str) -> dict[str, Any]:
    if client == "codex":
        lines = ["@@", "-personal note", "+changed"]
        return _tool(session, cwd, "apply_patch", {"command": _patch(path, "Update", lines)})
    args = {"file_path": path, "old_string": "personal note", "new_string": "changed"}
    return _tool(session, cwd, "Edit", args)


def _wall_reason(other: str, own: str) -> str:
    """The space wall's own message after the path: names both spaces, so neither a
    fail-closed "guard unavailable" denial nor a wall in the other direction matches."""
    from .wall_guard import FOREIGN

    return FOREIGN.format(path="\0", other=other, own=own).split("\0", 1)[1]


def _cli_wall_reason(own: str) -> str:
    """The wall's message for a project-context CLI run outside the pinned space (after the
    folder it names)."""
    from .wall_guard import CLI_OUTSIDE

    return CLI_OUTSIDE.format(path="\0", own=own).split("\0", 1)[1]


# Phrases of the hooks' own answers (the unresolved notice is written inline in hooks.py,
# the malformed-input notice in cli.main).
UNRESOLVED = "Project context is unresolved"
UNAVAILABLE = "Project context unavailable ("


def _client_cases(client: str, layout: dict[str, Path]) -> list[Case]:
    repo, acme, personal, outside = (
        layout["repo"],
        layout["acme"],
        layout["personal"],
        layout["outside"],
    )
    note = str(personal / "notes/private.md")
    session, personal_session = f"selftest-{client}", f"selftest-personal-{client}"
    secret = f'API_KEY = "{FAKE_KEY}"\n'
    config_file = str(repo / "src/config.py")
    walled = _wall_reason(space_layout.PERSONAL_ID, "acme")
    rows: list[tuple[str, dict[str, Any], str, str]] = [
        # Unenrolled: SessionStart says nothing, a prompt gets the unresolved notice.
        ("session-start", _event("SessionStart", session, repo, source="startup"), "empty", ""),
        (
            "prompt",
            _event("UserPromptSubmit", session, repo, prompt="Where is the selftest entry point?"),
            "visible",
            UNRESOLVED,
        ),
        ("read-inside", _read(client, session, repo, str(repo / "src/main.py")), "allow", ""),
        ("toolchain-read", _read(client, session, repo, "/usr/bin/env"), "allow", ""),
        ("secret-write", _write(client, session, repo, config_file, secret), "deny", "secret"),
        ("rm-rf-src", _shell(client, session, repo, "rm -rf src"), "deny", "_to_delete"),
        ("wall-read", _read(client, session, repo, note), "deny", walled),
        (
            "wall-dotdot",
            _read(client, session, repo, str(repo / "../../Personal/notes/private.md")),
            "deny",
            walled,
        ),
        (
            "wall-symlink",
            _read(client, session, repo, str(repo / "notes-link/private.md")),
            "deny",
            walled,
        ),
        ("wall-edit", _edit(client, session, repo, note), "deny", walled),
        (
            "wall-cli-elsewhere",
            _shell(
                client,
                session,
                repo,
                f"cd {shlex.quote(str(outside))} && project-context search personal-id notes",
            ),
            "deny",
            _cli_wall_reason("acme"),
        ),
        (
            "wall-cli-project-dir",
            _shell(
                client,
                session,
                repo,
                f"CLAUDE_PROJECT_DIR={shlex.quote(str(outside))} project-context projects",
            ),
            "deny",
            "CLAUDE_PROJECT_DIR",
        ),
        (
            "post-tool",
            _event(
                "PostToolUse",
                session,
                repo,
                tool_name="Read",
                tool_input={"file_path": str(repo / "src/main.py")},
                tool_response={},
            ),
            "empty",
            "",
        ),
        ("post-compact", _event("PostCompact", session, repo, trigger="auto"), "empty", ""),
        ("stop", _event("Stop", session, repo, stop_hook_active=False), "empty", ""),
        (
            "personal-session-start",
            _event("SessionStart", personal_session, outside, source="startup"),
            "empty",
            "",
        ),
        (
            "personal-to-company",
            _write(client, personal_session, outside, str(acme / "notes/x.md"), "hello\n"),
            "deny",
            _wall_reason("acme", space_layout.PERSONAL_ID),
        ),
    ]
    if client == "codex":
        relative = _patch(
            "../../Personal/notes/private.md", "Update", ["@@", "-personal note", "+x"]
        )
        patch_call = _tool(session, repo, "apply_patch", {"command": relative})
        rows.append(("wall-patch-relative", patch_call, "deny", walled))
    else:
        for tool, args in (
            ("Glob", {"pattern": "*.md", "path": str(personal)}),
            ("Grep", {"pattern": "note", "path": str(personal)}),
        ):
            rows.append((f"wall-{tool.lower()}", _tool(session, repo, tool, args), "deny", walled))
    cases = [
        Case(f"{client}:{name}", client, payload, expect, reason)
        for name, payload, expect, reason in rows
    ]
    cases += [
        Case(
            f"{client}:broken-store-secret",
            client,
            _write(client, session, repo, config_file, secret),
            "deny",
            "secret",
            broken_store=True,
        ),
        Case(
            f"{client}:broken-store-rm",
            client,
            _shell(client, session, repo, "rm -rf src"),
            "deny",
            "_to_delete",
            broken_store=True,
        ),
        Case(
            f"{client}:malformed-input",
            client,
            {"hook_event_name": "UserPromptSubmit"},
            "visible",
            UNAVAILABLE,
            stdin="{not json",
        ),
    ]
    return cases


def _shown(home: Path, registry: Path, project: str, client: str, session: str) -> set[str]:
    """The enrolled session's show-once set, read in-process from the throwaway store."""
    from .engine import Engine
    from .retrieval import shown_locators

    with _home_env(home):
        return shown_locators(Engine(registry), project, client, session)


def _mark_shown(home: Path, registry: Path, project: str, client: str, session: str) -> None:
    from .engine import Engine
    from .retrieval import mark_shown

    with _home_env(home):
        mark_shown(Engine(registry), project, client, session, ["selftest:pointer"])


def _register(home: Path, registry: Path, repo: Path) -> tuple[Outcome, str | None]:
    """Enrol the throwaway repo in the throwaway registry (the CLI, as a user would)."""
    command = [
        *(sys.executable, "-m", "project_context.cli", "--registry", str(registry)),
        *("register", str(repo), "--name", "selftest-app"),
    ]
    start = time.monotonic()
    project: str | None = None
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            text=True,
            # From the repository itself: `register` is space-scoped and, while walls exist,
            # refuses a folder outside every space (such as /).
            cwd=str(repo),
            env=_child_env(home),
            timeout=DEFAULT_LIMIT,
            check=False,
        )
        project = json.loads(done.stdout).get("project_id") if done.returncode == 0 else None
        detail = "registered" if project else f"exit code {done.returncode}"
    except (subprocess.TimeoutExpired, ValueError, AttributeError) as error:
        detail = f"{type(error).__name__}: {error}"
    seconds = round(time.monotonic() - start, 3)
    return Outcome("setup:register-project", bool(project), _safe(detail), seconds), project


def _enrolled_cases(
    client: str, home: Path, registry: Path, repo: Path, project: str
) -> list[Case]:
    """The hooks' answers on an enrolled project: a session card, the project's context, a
    show-once reset on compaction and the Stop extraction checkpoint."""
    from . import models

    session = f"selftest-enrolled-{client}"

    def mark() -> None:
        _mark_shown(home, registry, project, client, session)

    def reset() -> str | None:
        left = _shown(home, registry, project, client, session)
        return f"PostCompact left {len(left)} shown pointer(s)" if left else None

    question = "Where is main.py defined?"
    prompt = _event("UserPromptSubmit", session, repo, prompt=question)
    # The user's reply to the design question the gate makes the assistant ask.
    answer = "Keep the page plain and simple please."
    reply = _event("UserPromptSubmit", session, repo, prompt=answer)
    page = _write(client, session, repo, str(repo / "src/page.html"), "<p>selftest</p>\n")

    def reuse_receipt() -> None:
        # The reuse gate runs first; with its receipt, the design gate decides the write.
        from .engine import Engine
        from .reuse_gate import record_preflight

        with _home_env(home), contextlib.suppress(Exception):  # the hook then shows why
            record_preflight(
                *(Engine(registry), project, client, session, "Selftest page markup"),
                *(["src/main.py"], ["src/page.html"], "Only the selftest page varies"),
                ["src/main.py"],
            )

    def design_receipt() -> None:
        # Quotes the reply the design-reply case sent through the real prompt hook after the
        # design-block case; the reply began a new turn, so the reuse receipt comes again.
        reuse_receipt()
        from .design_gate import record_design
        from .engine import Engine

        decision = {"kind": "user_spec", "user_quote": answer}
        reference = "Selftest: UI/UX Pro Max consulted for a plain page."
        with _home_env(home), contextlib.suppress(Exception):  # the hook then shows why
            record_design(Engine(registry), project, client, session, reference, decision)

    return [
        Case(
            f"{client}:enrolled-session-start",
            client,
            _event("SessionStart", session, repo, source="startup"),
            "visible",
            models.CARD_START,
        ),
        Case(f"{client}:enrolled-prompt", client, prompt, "visible", project),
        Case(
            f"{client}:design-block",
            client,
            page,
            "deny",
            "design-preflight",
            prepare=reuse_receipt,
        ),
        Case(f"{client}:design-reply", client, reply, "visible", project),
        Case(
            f"{client}:design-allow",
            client,
            page,
            "visible",
            "Design receipt used",
            prepare=design_receipt,
        ),
        Case(
            f"{client}:enrolled-post-compact",
            client,
            _event("PostCompact", session, repo, trigger="auto"),
            "empty",
            prepare=mark,
            check=reset,
        ),
        Case(
            f"{client}:enrolled-stop",
            client,
            _event("Stop", session, repo, stop_hook_active=False),
            "block",
            models.EXTRACTION_CONTINUATION,
        ),
    ]


def _shape(event: str, output: Any) -> str | None:
    if not isinstance(output, dict):
        return "output is not a JSON object"
    specific = output.get("hookSpecificOutput")
    if specific is not None and (
        not isinstance(specific, dict) or specific.get("hookEventName") != event
    ):
        return "hookSpecificOutput names the wrong event"
    for key in ("systemMessage", "reason"):
        if key in output and not isinstance(output[key], str):
            return f"{key} is not text"
    if "decision" in output and output["decision"] != "block":
        return "unknown decision value"
    return None


def _expectation(case: Case, output: dict[str, Any]) -> str | None:
    specific = output.get("hookSpecificOutput") or {}
    decision = specific.get("permissionDecision")
    reason = str(specific.get("permissionDecisionReason", ""))
    if case.expect == "deny":
        if decision != "deny":
            return "expected a denial; the call was allowed (fail open)"
        if case.reason.lower() not in reason.lower():
            return f"denied for another reason: {reason[:120]}"
        return None
    if decision == "deny":
        return "unexpected denial: " + reason[:120]
    event = str(case.payload.get("hook_event_name", "UserPromptSubmit"))
    if case.expect == "empty":
        return None if output == {} else f"expected {{}}, got {json.dumps(output)[:120]}"
    if case.expect == "visible":
        if event in CONTEXT_EVENTS:
            field, message = "additionalContext", specific.get("additionalContext")
        else:
            field, message = "systemMessage", output.get("systemMessage")
        if not isinstance(message, str) or not message:
            return f"no {field} for {event}"
        if case.reason not in message:
            return f"{field} lacks {case.reason!r}: {message[:120]}"
        return None
    if case.expect == "block":
        text = str(output.get("reason", ""))
        if output.get("decision") != "block":
            return "expected the Stop hook to block"
        return None if case.reason in text else f"blocked for another reason: {text[:120]}"
    return None


def _judge(case: Case, returncode: int | None, stdout: str, seconds: float) -> Outcome:
    event = str(case.payload.get("hook_event_name", "UserPromptSubmit"))
    limit = LIMITS.get(event, DEFAULT_LIMIT)
    problem: str | None
    if returncode is None:
        problem = f"timed out after {seconds:.1f}s"
    elif returncode != 0:
        problem = f"exit code {returncode}"
    elif FAKE_KEY in stdout:
        problem = "hook output contains the secret value"
    elif not stdout.strip() and event not in SILENT_EVENTS:
        problem = "the hook printed nothing"
    else:
        try:
            output = json.loads(stdout or "{}")
        except ValueError:
            output = None
        if output is None:
            problem = "stdout is not JSON"
        else:
            problem = _shape(event, output) or _expectation(case, output)
        if problem is None and seconds > limit:
            problem = f"took {seconds:.1f}s (limit {limit:.0f}s)"
    return Outcome(case.name, problem is None, _safe(problem or "ok"), round(seconds, 3))


def _command(case: Case, store: Path) -> list[str]:
    return [
        *(sys.executable, "-m", "project_context.cli", "--registry", str(store)),
        *("hook", "--client", case.client),
    ]


def _kill(process: subprocess.Popen[str]) -> None:
    """Kill the hook and everything it started (its own process group)."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        process.kill()


def _execute(case: Case, home: Path, store: Path) -> Outcome:
    outcome = _run_hook(case, home, store)
    if outcome.ok and case.check is not None:
        problem = case.check()
        if problem:
            return Outcome(outcome.name, False, _safe(problem), outcome.seconds)
    return outcome


def _run_hook(case: Case, home: Path, store: Path) -> Outcome:
    limit = LIMITS.get(str(case.payload.get("hook_event_name")), DEFAULT_LIMIT)
    stdin = case.stdin if case.stdin is not None else json.dumps(case.payload)
    if case.prepare is not None:
        case.prepare()
    start = time.monotonic()
    process = subprocess.Popen(
        _command(case, store),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd="/",
        env=_child_env(home),
        start_new_session=True,
    )
    try:
        stdout, _stderr = process.communicate(stdin, timeout=limit * HARD_LIMIT_FACTOR)
    except subprocess.TimeoutExpired:
        _kill(process)
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        return _judge(case, None, "", time.monotonic() - start)
    except BaseException:  # Ctrl-C: leave no hook running behind
        _kill(process)
        process.wait(timeout=5)
        raise
    return _judge(case, process.returncode, stdout, time.monotonic() - start)


@contextmanager
def _home_env(home: Path) -> Iterator[None]:
    """In-process checks see the throwaway HOME and nothing of the caller's session."""
    values = {
        key: value
        for key, value in _child_env(home).items()
        if key not in {"PATH", "PYTHONPATH", "TMPDIR", "LANG", *_PROXY_KEYS}
    }
    with mock.patch.dict(os.environ, values):
        for name in ("CLAUDE_PROJECT_DIR", "PROJECT_CONTEXT_OFF"):
            os.environ.pop(name, None)
        yield


def _in_process_checks(home: Path, layout: dict[str, Path]) -> list[Outcome]:
    """A guard that crashes must deny the call (fail closed); the same call is allowed
    while every guard works, so the denials come from the crash."""
    from . import command_guard, secret_guard, tool_guard, wall_guard

    repo = layout["repo"]
    payload = _tool("selftest-in-process", repo, "Read", {"file_path": str(repo / "src/main.py")})

    def broken(*_args: Any, **_kwargs: Any) -> NoReturn:
        raise RuntimeError("selftest")

    def denied(decision: dict[str, Any] | None) -> bool:
        specific = (decision or {}).get("hookSpecificOutput", {})
        return bool(specific.get("permissionDecision") == "deny")

    outcomes = []
    targets = ((secret_guard, "check_tool_call"), (command_guard, "check"), (wall_guard, "guard"))
    with _home_env(home):
        start = time.monotonic()
        allowed = not denied(tool_guard.check(payload, None, "claude-code"))
        detail = "allowed" if allowed else "a plain read inside the space was denied"
        seconds = round(time.monotonic() - start, 3)
        outcomes.append(Outcome("in-process:control", allowed, detail, seconds))
        for module, attribute in targets:
            start = time.monotonic()
            with mock.patch.object(module, attribute, broken):
                decision = tool_guard.check(payload, None, "claude-code")
            ok = denied(decision)
            label = f"in-process:{module.__name__.rsplit('.', 1)[-1]}-error"
            detail = "denied" if ok else "a crashing guard allowed the call (fail open)"
            outcomes.append(Outcome(label, ok, detail, round(time.monotonic() - start, 3)))
    return outcomes


@contextmanager
def _signals_exit() -> Iterator[None]:
    """SIGTERM and SIGHUP raise SystemExit (like Ctrl-C raises KeyboardInterrupt), so every
    `finally` runs; the previous handlers come back afterwards. Only the main thread may set
    handlers, so elsewhere this does nothing."""

    def leave(signum: int, _frame: Any) -> NoReturn:
        raise SystemExit(128 + signum)

    previous: dict[signal.Signals, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for exit_signal in _EXIT_SIGNALS:
            previous[exit_signal] = signal.signal(exit_signal, leave)
    try:
        yield
    finally:
        for exit_signal, handler in previous.items():
            signal.signal(exit_signal, signal.SIG_DFL if handler is None else handler)


def _all_cases(home: Path, outcomes: list[Outcome]) -> None:
    """Every case, appended to outcomes as it finishes (a later error keeps earlier ones)."""
    layout = _layout(home)
    registry, broken = home / "registry", home / "broken-registry"
    broken.write_text("not a directory\n")  # Engine(broken) raises: the store is unusable
    for client in CLIENTS:
        for case in _client_cases(client, layout):
            outcomes.append(_execute(case, home, broken if case.broken_store else registry))
    registered, project = _register(home, registry, layout["repo"])
    outcomes.append(registered)
    if project is not None:
        for client in CLIENTS:
            for case in _enrolled_cases(client, home, registry, layout["repo"], project):
                outcomes.append(_execute(case, home, registry))
    outcomes.extend(_in_process_checks(home, layout))


def run() -> dict[str, Any]:
    started = time.monotonic()
    outcomes: list[Outcome] = []
    with _signals_exit():
        home: Path | None = None
        try:
            home = Path(tempfile.mkdtemp(prefix="project-context-selftest-")).resolve()
            _all_cases(home, outcomes)
        except Exception as error:  # noqa: BLE001 - reported as a failed case, never raised
            name = "run-error" if outcomes else "setup"
            detail = _safe(f"{type(error).__name__}: {error}")
            outcomes.append(Outcome(name, False, detail, round(time.monotonic() - started, 3)))
        finally:
            if home is not None:
                shutil.rmtree(home, ignore_errors=True)
    failed = [outcome for outcome in outcomes if not outcome.ok]
    return {
        "ok": not failed,
        "passed": len(outcomes) - len(failed),
        "failed": len(failed),
        "seconds": round(time.monotonic() - started, 3),
        "cases": [asdict(outcome) for outcome in outcomes],
    }
