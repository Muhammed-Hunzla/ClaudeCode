# Phase A Enforcement Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enforce secrets protection, verify-before-done and destructive-command protection through the shared project-context hook in Claude Code and Codex.

**Architecture:** Three new pure-Python modules (`secret_guard`, `command_guard`, `verify_gate`) plus two shared helpers (`shell_words` for command parsing, `tool_guard` for hook payloads and deny output) are dispatched from the existing `hooks.handle_hook`. PreToolUse guards need no database and fail closed. The verify gate uses a per-turn git snapshot stored in the project store. The installer adds owned security settings through one generalised owned-entry helper.

**Tech Stack:** Python 3.11+ standard library (package), Python 3.9-compatible installer, SQLite, git CLI, optional gitleaks, pytest, ruff, mypy, uv.

Spec: `docs/superpowers/specs/2026-12-09-phase-a-enforcement-design.md`

## Global Constraints

- Package code: Python >= 3.11, standard library only; ruff line length 100; `mypy src` clean.
- `scripts/install-environment.py` must still compile on `/usr/bin/python3` (3.9): no `match`, no `X | Y` type syntax, no `tomllib`.
- No new runtime dependencies. gitleaks is optional and never required.
- Guards never print, log or return a secret value; reasons name rules only.
- PreToolUse guard failures deny the call (fail closed). Verify-gate failures allow the turn with a visible message.
- Before the first file edit in each turn, record a reuse receipt with `project-context reuse-preflight` (the repository hook requires it).
- Commit only when the user explicitly authorizes it; "Checkpoint" steps run the checks and stage nothing unless authorized.
- Package checks: `cd packages/project_context && uv run --group dev pytest -q && uv run --group dev ruff check src tests && uv run --group dev ruff format --check src tests && uv run --group dev mypy src`
- Installer checks: `cd <repo root> && uv run --python 3.13 --with pytest --with jsonschema python -m pytest -q tests && /usr/bin/python3 -m py_compile scripts/install-environment.py`

## File Structure

| File | Responsibility |
|---|---|
| `packages/project_context/src/project_context/shell_words.py` (new) | Quote-aware shell helpers: `unquoted`, `segments`, `substitutions`, `words`, `redirect_targets`, `is_scratch_path` |
| `packages/project_context/src/project_context/tool_guard.py` (new) | Hook payload helpers (`tool_name`, `tool_input`, `command_text`, `SHELL_TOOLS`), `deny()`, and the fail-closed `check()` entry point |
| `packages/project_context/src/project_context/secret_guard.py` (new) | Secret rules, `scan`, `redact`, `scan_gitleaks`, `check_tool_call` |
| `packages/project_context/src/project_context/command_guard.py` (new) | Destructive, secret-revealing and `.env`-writing command checks |
| `packages/project_context/src/project_context/verify_gate.py` (new) | Turn snapshot, changed files, check command detection/config, run, weakening scan, proof file, Stop decision |
| `packages/project_context/src/project_context/reuse_gate.py` (modify) | Import shared helpers instead of defining them |
| `packages/project_context/src/project_context/ingest.py` (modify) | `redact()` delegates string redaction to `secret_guard.redact` |
| `packages/project_context/src/project_context/hooks.py` (modify) | PreToolUse guard order; UserPromptSubmit snapshot; Stop verify verdict |
| `packages/project_context/src/project_context/cli.py` (modify) | Fail-closed PreToolUse on engine errors; `verify-command` subcommand |
| `scripts/install-environment.py` (modify) | `_own_entries`, `_own_value`, `security_settings`, hook handler fields, gitleaks notice |
| `home/hooks/gitignore-guard.sh` (modify) | Add `_to_delete/` to precise ignores |
| `home/rules/secrets.md`, `verification.md`, `code-quality.md` (modify) | Rule text for the enforced behaviour |
| Tests (new) | `tests/test_shell_words.py`, `test_secret_guard.py`, `test_command_guard.py`, `test_verify_gate.py`, `test_guard_hooks.py` in the package; additions to root `tests/test_install_environment.py` |

---

### Task 0: Confirm hook handler fields in both clients

**Files:**
- Modify: `docs/superpowers/specs/2026-12-09-phase-a-enforcement-design.md` (record findings under "Installer")

**Interfaces:**
- Produces: two facts used by Task 8 and Task 6: whether Claude Code accepts `"onFailure": "block"` on a hook handler, and the Codex hook timeout field name and default.

- [ ] **Step 1: Read the Claude Code hooks reference**

Fetch `https://code.claude.com/docs/en/hooks` (WebFetch or the web-fetch agent) and record: the exact handler field that makes a failing hook block (expected `onFailure` with value `"block"`, minimum version 2.1.295), and the handler `timeout` field and default.

- [ ] **Step 2: Read the Codex hooks reference**

Fetch `https://learn.chatgpt.com/docs/hooks` and record: whether a handler accepts a `timeout` field (name and unit) and the default Stop hook timeout.

- [ ] **Step 3: Record the results**

Add a short "Confirmed handler fields (Task 0)" bullet list to the spec's Installer section with the four facts and the two URLs. If Claude Code does not document `onFailure`, Task 8 omits it (the guards already deny on their own errors). If Codex has no handler timeout, set `CODEX_STOP_BUDGET_SECONDS` in Task 6 to the documented default minus 10; if no default is documented, use 50.

---

### Task 1: Shared shell and payload helpers

**Files:**
- Create: `packages/project_context/src/project_context/shell_words.py`
- Create: `packages/project_context/src/project_context/tool_guard.py`
- Modify: `packages/project_context/src/project_context/reuse_gate.py:1-71,170-196`
- Test: `packages/project_context/tests/test_shell_words.py`

**Interfaces:**
- Produces:
  - `shell_words.unquoted(command: str) -> str`
  - `shell_words.segments(command: str) -> list[str]`
  - `shell_words.substitutions(command: str) -> list[str]`
  - `shell_words.words(segment: str) -> list[str]`
  - `shell_words.redirect_targets(text: str) -> list[str]`
  - `shell_words.is_scratch_path(target: str) -> bool`
  - `tool_guard.SHELL_TOOLS: frozenset[str]`, `tool_guard.tool_name(payload) -> str`, `tool_guard.tool_input(payload) -> dict`, `tool_guard.command_text(args: dict) -> str`
  - `tool_guard.deny(reason: str) -> dict`
  - `tool_guard.check(payload: dict) -> dict | None` (wired to guards in Task 5)

- [ ] **Step 1: Write the failing tests**

```python
# packages/project_context/tests/test_shell_words.py
import tempfile

from project_context import shell_words, tool_guard


def test_segments_split_outside_quotes_only():
    command = "echo 'a; b' && rm -rf src | tee log; git status\nls"
    assert shell_words.segments(command) == [
        "echo 'a; b' ",
        " rm -rf src ",
        " tee log",
        " git status",
        "ls",
    ]


def test_substitutions_and_words():
    assert shell_words.substitutions("echo $(rm -rf x) `ls y`") == ["rm -rf x", "ls y"]
    assert shell_words.words("rm -rf 'my dir' b") == ["rm", "-rf", "my dir", "b"]
    assert shell_words.words("echo 'unterminated") == ["echo", "'unterminated"]


def test_unquoted_keeps_reexecuted_text():
    assert "python" not in shell_words.unquoted("echo 'python is a word'")
    assert "rm -rf" in shell_words.unquoted("bash -c 'rm -rf src'")


def test_redirects_and_scratch_paths():
    assert shell_words.redirect_targets("pytest > /tmp/out.log 2>&1") == ["/tmp/out.log"]
    assert shell_words.is_scratch_path(f"{tempfile.gettempdir()}/x/run.log")
    assert not shell_words.is_scratch_path("/tmp/../Users/someone/file.py")


def test_payload_helpers_and_deny_shape():
    payload = {"tool_name": "mcp__x__Bash", "tool_input": {"command": ["bash", "-lc", "ls -la"]}}
    assert tool_guard.tool_name(payload) == "bash"
    assert tool_guard.command_text(tool_guard.tool_input(payload)) == "bash -lc 'ls -la'"
    decision = tool_guard.deny("because")
    assert decision["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert decision["hookSpecificOutput"]["permissionDecisionReason"] == "because"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_shell_words.py`
Expected: FAIL with `ImportError: cannot import name 'shell_words'`.

- [ ] **Step 3: Implement `shell_words.py`**

```python
"""Quote-aware shell command helpers shared by tool guards. Not a complete shell parser."""

import os
import re
import shlex
import tempfile

# Quoted text is data unless a shell re-executes it or it contains command substitution.
_REEXECUTES = re.compile(r"\b(?:bash|sh|zsh|dash|ksh|fish|eval|source)\b")
_SINGLE_QUOTED = re.compile(r"'[^']*'")
_DOUBLE_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
_REDIRECT = re.compile(r"(?<![\d&])>{1,2}(?!&)\s*(\S*)")
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
SCRATCH_ROOTS = tuple(
    {
        os.path.realpath(root)
        for root in (tempfile.gettempdir(), "/tmp", "/private/tmp", "/var/folders")
    }
)


def unquoted(command: str) -> str:
    """Drop quoted literals that the shell will not execute as code."""
    stripped = _DOUBLE_QUOTED.sub(
        lambda match: match.group(0) if "$(" in match.group(0) or "`" in match.group(0) else " ",
        command,
    )
    stripped = _SINGLE_QUOTED.sub(" ", stripped)
    # A shell or eval outside the quotes runs the quoted text, so keep it for scanning.
    return command if _REEXECUTES.search(stripped) else stripped


def segments(command: str) -> list[str]:
    """Split on ; & | and newlines that are outside quotes."""
    parts: list[str] = []
    current: list[str] = []
    quote = ""
    escaped = False
    for char in command:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\" and quote != "'":
            current.append(char)
            escaped = True
            continue
        if quote:
            current.append(char)
            if char == quote:
                quote = ""
            continue
        if char in "'\"":
            quote = char
            current.append(char)
            continue
        if char in ";&|\n":
            if current and "".join(current).strip():
                parts.append("".join(current))
            current = []
            continue
        current.append(char)
    if current and "".join(current).strip():
        parts.append("".join(current))
    return parts


def substitutions(command: str) -> list[str]:
    """Bodies of $(...) and backtick substitutions (one nesting level)."""
    return [first or second for first, second in _SUBSTITUTION.findall(command)]


def words(segment: str) -> list[str]:
    try:
        return shlex.split(segment)
    except ValueError:
        return segment.split()


def redirect_targets(text: str) -> list[str]:
    return [target for target in _REDIRECT.findall(text) if target]


def is_scratch_path(target: str) -> bool:
    """Redirects to /dev/null or a temp directory cannot change project source."""
    if target == "/dev/null":
        return True
    if not target.startswith("/"):
        return False
    resolved = os.path.realpath(os.path.normpath(target))
    return any(resolved == root or resolved.startswith(root + os.sep) for root in SCRATCH_ROOTS)
```

- [ ] **Step 4: Implement `tool_guard.py`**

```python
"""PreToolUse guards that run in every folder, before project resolution. They fail closed."""

import shlex
from typing import Any

SHELL_TOOLS = frozenset({"bash", "exec_command", "shell", "shell_command"})


def tool_name(payload: dict[str, Any]) -> str:
    return str(payload.get("tool_name", "")).lower().split("__")[-1].rsplit(".", 1)[-1]


def tool_input(payload: dict[str, Any]) -> dict[str, Any]:
    args = payload.get("tool_input") or payload.get("arguments") or {}
    return args if isinstance(args, dict) else {}


def command_text(args: dict[str, Any]) -> str:
    command = args.get("command") or args.get("cmd") or ""
    if isinstance(command, list):
        return shlex.join(str(part) for part in command)
    return str(command)


def deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def check(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Secret and command guards; any internal error denies the call."""
    try:
        from . import command_guard, secret_guard

        reason = secret_guard.check_tool_call(payload) or command_guard.check(payload)
    except Exception as exc:  # noqa: BLE001 - fail closed on any guard error
        return deny(
            "Tool guard unavailable ("
            + type(exc).__name__
            + "); the call was blocked. Retry, or ask the user to run it."
        )
    return deny(reason) if reason else None
```

Note: `check()` imports `command_guard` and `secret_guard`, which arrive in Tasks 2–4. Until then `check()` denies with `ModuleNotFoundError`; it is not wired into hooks until Task 5.

- [ ] **Step 5: Refactor `reuse_gate.py` to use the shared helpers**

Replace the module header (imports and constants through `_unquoted`) with:

```python
import json
import re
import shlex
import uuid
from typing import Any

from . import shell_words, tool_guard

# Interpreter invocations that only run verification tools, not arbitrary code.
_VERIFY_MODULE = re.compile(r"\bpython\d*(?:\.\d+)?\s+-m\s+(?:pytest|unittest|mypy)\b")
_INTERPRETER = re.compile(r"\b(?:python\d*(?:\.\d+)?|node|perl|ruby)\b")
```

Replace `_may_write` with:

```python
def _may_write(payload: dict[str, Any]) -> bool:
    name = tool_guard.tool_name(payload)
    if name in {"write", "edit", "multiedit", "apply_patch", "write_file", "edit_file"}:
        return True
    if name not in tool_guard.SHELL_TOOLS:
        return False
    # The receipt command itself needs no exemption: its JSON map is quoted data.
    command = shell_words.unquoted(tool_guard.command_text(tool_guard.tool_input(payload)))
    # Deliberately conservative for code-capable shells; read-only tools and
    # verification runs remain available. This is not an exhaustive shell security parser.
    if any(not shell_words.is_scratch_path(t) for t in shell_words.redirect_targets(command)):
        return True
    return bool(
        re.search(r"\b(?:apply_patch|tee|touch|cp|mv|rm)\b", command)
        or _INTERPRETER.search(_VERIFY_MODULE.sub("", command))
        or re.search(r"\bsed\s+-\w*i", command)
    )
```

In `check_reuse_preflight`, replace the inline deny dictionary with:

```python
    return tool_guard.deny(
        "Modular pre-edit receipt missing for this project/session/turn. "
        "Inspect existing source with read-only tools, then run this CLI command with REAL map values "
        "(replace every descriptive placeholder). Text narration alone does not save a receipt. "
        + command
        + ". After a successful receipt, retry the write. "
        "For a truly empty new project, use inspected_paths=[] and new_project=true. "
        "Do not bypass the checkpoint. This applies to both clients; follow reusability.md."
    )
```

Update `tests/test_reuse_gate.py` imports: `_may_write` stays in `reuse_gate`; no test changes are needed beyond confirming they pass.

- [ ] **Step 6: Run the tests to verify they pass**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_shell_words.py tests/test_reuse_gate.py`
Expected: PASS (the 33 existing reuse-gate tests plus 5 new).

- [ ] **Step 7: Checkpoint**

Run the package checks from Global Constraints. Expected: all pass. Stage nothing unless the user has authorized a commit.

---

### Task 2: Secret rule set and memory redaction

**Files:**
- Create: `packages/project_context/src/project_context/secret_guard.py`
- Modify: `packages/project_context/src/project_context/ingest.py:13-42`
- Test: `packages/project_context/tests/test_secret_guard.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `secret_guard.Finding(rule: str, start: int, end: int)` (NamedTuple)
  - `secret_guard.scan(text: str, strict: bool = False) -> list[Finding]`
  - `secret_guard.redact(text: str) -> str`
  - `secret_guard.scan_gitleaks(text: str, timeout: float = 5.0) -> list[str] | None`

- [ ] **Step 1: Write the failing tests**

Test fixtures are assembled at runtime so no literal secret appears in the source file.

```python
# packages/project_context/tests/test_secret_guard.py
import pytest

from project_context import secret_guard

AWS = "AKIA" + "Q7ZK3MNB8YVHT2LP"
GITHUB = "ghp_" + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7d"
SLACK = "xoxb-" + "1234567890-abcdefghij"
STRIPE = "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc"
GOOGLE = "AIza" + "SyD-9tSrke72PouQMnMX-a7eZSW0jkFMBWY"
OPENAI = "sk-proj-" + "T3BlbkFJq8Zr1Xv5Lm2Np7Qw"
ANTHROPIC = "sk-ant-" + "api03-Zq8Xv5Lm2Np7Qw4Rt9Yu"
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.SflKxwRJSMeKKF2QT4fwpMeJf36"
PEM = "-----BEGIN " + "PRIVATE KEY-----\nMIIEvQIBADAN\n-----END " + "PRIVATE KEY-----"


@pytest.mark.parametrize(
    "text, rule",
    [
        (f"key = {AWS}", "aws-access-key"),
        (f"token {GITHUB}", "github-token"),
        (f"slack {SLACK}", "slack-token"),
        (f"stripe {STRIPE}", "stripe-key"),
        (f"google {GOOGLE}", "google-api-key"),
        (f"openai {OPENAI}", "openai-key"),
        (f"anthropic {ANTHROPIC}", "anthropic-key"),
        (f"auth {JWT}", "jwt"),
        ("Authorization: Bearer " + "Zq8Xv5Lm2Np7Qw4Rt9YuIo3P", "bearer-token"),
        (PEM, "private-key"),
        ('API_KEY="' + "Zq8Xv5Lm2Np7Qw4Rt9Yu" + '"', "assigned-secret"),
    ],
)
def test_each_rule_detects_its_secret(text, rule):
    assert [finding.rule for finding in secret_guard.scan(text)] == [rule]


@pytest.mark.parametrize(
    "text",
    [
        "AKIAIOSFODNN7EXAMPLE",
        "API_KEY=changeme",
        "API_KEY=your-api-key-here",
        "token: ${GITHUB_TOKEN}",
        "password = process.env.DB_PASSWORD",
        "API_KEY=<insert-key>",
        "password=xxxxxxxxxxxxxxxx",
        "the token expired, ask for a new one",
        "def test_password_reset(): pass",
    ],
)
def test_placeholders_and_prose_are_not_findings(text):
    assert secret_guard.scan(text) == []


def test_block_mode_ignores_low_entropy_values_but_strict_mode_redacts_them():
    text = "api_key=supersecretvalue and safe"
    assert secret_guard.scan(text) == []
    assert [f.rule for f in secret_guard.scan(text, strict=True)] == ["assigned-secret"]
    assert secret_guard.redact(text) == "api_key=[REDACTED:assigned-secret] and safe"


def test_redact_never_leaks_values_and_keeps_surrounding_text():
    redacted = secret_guard.redact(f"use {AWS} and {PEM} please")
    assert AWS not in redacted and "MIIEvQIBADAN" not in redacted
    assert redacted.startswith("use [REDACTED:aws-access-key] and [REDACTED:private-key]")


def test_findings_do_not_overlap_and_prefer_specific_rules():
    findings = secret_guard.scan(f"ANTHROPIC_API_KEY={ANTHROPIC}")
    assert [f.rule for f in findings] == ["anthropic-key"]


def test_gitleaks_absent_returns_none(monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    assert secret_guard.scan_gitleaks("anything") is None


def test_gitleaks_exit_codes(monkeypatch):
    class Result:
        def __init__(self, code):
            self.returncode = code

    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: "/bin/gitleaks")
    monkeypatch.setattr(secret_guard.subprocess, "run", lambda *a, **k: Result(1))
    assert secret_guard.scan_gitleaks("x") == ["gitleaks"]
    monkeypatch.setattr(secret_guard.subprocess, "run", lambda *a, **k: Result(0))
    assert secret_guard.scan_gitleaks("x") == []
    monkeypatch.setattr(secret_guard.subprocess, "run", lambda *a, **k: Result(126))
    assert secret_guard.scan_gitleaks("x") is None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_secret_guard.py`
Expected: FAIL with `ImportError: cannot import name 'secret_guard'`.

- [ ] **Step 3: Implement `secret_guard.py` (rules, scan, redact, gitleaks)**

```python
"""One secret rule set for tool guards and memory redaction. Never returns secret values."""

import math
import re
import shutil
import subprocess
from typing import NamedTuple


class Finding(NamedTuple):
    rule: str
    start: int
    end: int


# Order matters: more specific rules first, because overlapping findings keep the first.
RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private-key",
        re.compile(
            r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----.*?"
            r"(?:-----END (?:[A-Z]+ )*PRIVATE KEY-----|\Z)",
            re.DOTALL,
        ),
    ),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})")),
    ("slack-token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    ("stripe-key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("bearer-token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{20,}")),
)
_ASSIGNED = re.compile(
    r"""(?i)\b(?:password|passwd|secret|client[_-]?secret|token|access[_-]?token|"""
    r"""auth[_-]?token|api[_-]?key|apikey|access[_-]?key|private[_-]?key)\b"""
    r"""["']?\s*[:=]\s*["']?([^\s"',;}]+)"""
)
_PLACEHOLDER = re.compile(
    r"(?i)^(?:x+|\*+|\.+|changeme|change[_-]?me|example\w*|dummy\w*|test\w*|"
    r"placeholder\w*|your[_-].*|<.*>|\$\{.*\}|\{\{.*\}\}|none|null|true|false)$"
)
_PLACEHOLDER_WORDS = ("example", "placeholder", "dummy", "changeme", "your-", "your_", "xxxx")


def _placeholder(value: str) -> bool:
    text = value.strip().strip("'\"")
    lower = text.lower()
    if not text or len(set(text)) == 1:
        return True
    if text.startswith("$") or any(w in lower for w in ("process.env", "environ", "getenv")):
        return True
    return bool(_PLACEHOLDER.match(text)) or any(word in lower for word in _PLACEHOLDER_WORDS)


def _entropy(value: str) -> float:
    counts = {char: value.count(char) for char in set(value)}
    return -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())


def scan(text: str, strict: bool = False) -> list[Finding]:
    """Block mode keeps false positives rare; strict mode is for memory redaction."""
    found: list[Finding] = []

    def add(rule: str, start: int, end: int) -> None:
        if not any(start < other.end and other.start < end for other in found):
            found.append(Finding(rule, start, end))

    for rule, pattern in RULES:
        for match in pattern.finditer(text):
            if not _placeholder(match.group(0)):
                add(rule, match.start(), match.end())
    for match in _ASSIGNED.finditer(text):
        value = match.group(1)
        if _placeholder(value):
            continue
        if not strict and (len(value) < 12 or _entropy(value) < 3.5):
            continue
        add("assigned-secret", match.start(1), match.end(1))
    return sorted(found, key=lambda finding: finding.start)


def redact(text: str) -> str:
    out = text
    for finding in reversed(scan(text, strict=True)):
        out = out[: finding.start] + f"[REDACTED:{finding.rule}]" + out[finding.end :]
    return out


def scan_gitleaks(text: str, timeout: float = 5.0) -> list[str] | None:
    """Extra coverage when gitleaks is installed; None means it could not decide."""
    executable = shutil.which("gitleaks")
    if executable is None or len(text.encode()) > 1_000_000:
        return None
    try:
        result = subprocess.run(
            [executable, "stdin", "--no-banner", "--redact", "--log-level", "error"],
            input=text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode == 0:
        return []
    if result.returncode == 1:
        return ["gitleaks"]
    return None
```

- [ ] **Step 4: Delegate `ingest.redact` to the shared rules**

In `ingest.py`, remove the `SECRET_VALUE` regex and the two `re.sub` blocks inside `redact`, import the shared function, and keep the key-based dictionary redaction:

```python
from .secret_guard import redact as redact_secrets

SECRET_KEY = re.compile(
    r"(secret|password|passwd|token|api[_-]?key|authorization|credential)", re.IGNORECASE
)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if SECRET_KEY.search(str(k)) else redact(v) for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return redact_secrets(value)
    return value
```

Then confirm no other module used the removed constant:

Run: `cd packages/project_context && grep -rn "SECRET_VALUE" src tests`
Expected: no output.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_secret_guard.py tests/test_core.py tests/test_extraction.py`
Expected: PASS. If `test_extraction.py::test_entity_relation_validation_redaction` asserts the exact string `[REDACTED]` for a value (not a dict key), update that assertion to `"[REDACTED"` (prefix) and note it in the checkpoint.

- [ ] **Step 6: Checkpoint**

Run the package checks. Expected: all pass.

---

### Task 3: Secret checks on tool calls

**Files:**
- Modify: `packages/project_context/src/project_context/secret_guard.py` (append)
- Test: `packages/project_context/tests/test_secret_guard.py` (append)

**Interfaces:**
- Consumes: `tool_guard.tool_name`, `tool_guard.tool_input`, `tool_guard.command_text`, `tool_guard.SHELL_TOOLS`, `scan`, `scan_gitleaks`.
- Produces: `secret_guard.check_tool_call(payload: dict) -> str | None` (a deny reason, or None); `secret_guard.is_env_file(path: str) -> bool`.

- [ ] **Step 1: Write the failing tests**

```python
# appended to packages/project_context/tests/test_secret_guard.py
def _call(tool, **tool_input):
    return {"tool_name": tool, "tool_input": tool_input}


@pytest.mark.parametrize(
    "payload",
    [
        _call("Write", file_path="src/config.py", content=f"KEY = '{AWS}'"),
        _call("Edit", file_path="app.js", old_string="a", new_string=f"const t = '{GITHUB}'"),
        _call("MultiEdit", file_path="a.py", edits=[{"old_string": "a", "new_string": PEM}]),
        _call("NotebookEdit", notebook_path="n.ipynb", new_source=f"k = '{STRIPE}'"),
        _call("Bash", command=f"curl -H 'Authorization: Bearer {OPENAI}' https://x"),
        _call(
            "apply_patch",
            command=f"*** Begin Patch\n*** Update File: a.py\n+TOKEN = '{SLACK}'\n*** End Patch",
        ),
    ],
)
def test_tool_calls_containing_secrets_are_denied(payload, monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    reason = secret_guard.check_tool_call(payload)
    assert reason and "looks like a secret" in reason
    for value in (AWS, GITHUB, STRIPE, OPENAI, SLACK, "MIIEvQIBADAN"):
        assert value not in reason


def test_patch_removed_lines_are_not_scanned(monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    patch = f"*** Begin Patch\n*** Update File: a.py\n-TOKEN = '{SLACK}'\n+TOKEN = env('T')\n*** End Patch"
    assert secret_guard.check_tool_call(_call("apply_patch", command=patch)) is None


@pytest.mark.parametrize("path", [".env", "app/.env.local", "/abs/.env.production"])
def test_env_files_cannot_be_edited(path):
    assert ".env" in secret_guard.check_tool_call(_call("Write", file_path=path, content="A=1"))


@pytest.mark.parametrize("path", [".env.example", "cfg/.env.sample", ".env.template"])
def test_env_templates_are_editable_even_with_key_like_values(path, monkeypatch):
    monkeypatch.setattr(secret_guard.shutil, "which", lambda _name: None)
    payload = _call("Write", file_path=path, content=f"AWS_KEY={AWS}")
    assert secret_guard.check_tool_call(payload) is None


def test_patch_adding_env_file_is_denied():
    patch = "*** Begin Patch\n*** Add File: .env\n+A=1\n*** End Patch"
    assert ".env" in secret_guard.check_tool_call(_call("apply_patch", command=patch))


def test_gitleaks_hit_alone_denies(monkeypatch):
    monkeypatch.setattr(secret_guard, "scan_gitleaks", lambda text: ["gitleaks"])
    reason = secret_guard.check_tool_call(_call("Write", file_path="a.txt", content="plain"))
    assert "gitleaks" in reason


def test_unrelated_tools_are_ignored():
    assert secret_guard.check_tool_call(_call("Read", file_path=".env")) is None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_secret_guard.py`
Expected: FAIL with `AttributeError: module 'project_context.secret_guard' has no attribute 'check_tool_call'`.

- [ ] **Step 3: Implement `check_tool_call`**

Add `from . import tool_guard` to the imports at the top of `secret_guard.py` (no cycle: `tool_guard` imports the guards only inside `check()`), then append:

```python
_ENV_FILE = re.compile(r"(?:^|/)\.env(?:\.[^/]+)?$")
_ENV_TEMPLATE = re.compile(r"(?:^|/)\.env\.(?:example|sample|template)$")
_PATCH_PATH = re.compile(r"^\*\*\* (?:Add File|Update File|Move to): (.+)$", re.MULTILINE)


def is_env_file(path: str) -> bool:
    path = path.strip().strip("'\"")
    return bool(_ENV_FILE.search(path)) and not _ENV_TEMPLATE.search(path)


def _is_template(path: str) -> bool:
    return bool(_ENV_TEMPLATE.search(path.strip().strip("'\"")))


def _patch_parts(text: str) -> tuple[list[str], str]:
    paths = [match.strip() for match in _PATCH_PATH.findall(text)]
    added = [
        line[1:]
        for line in text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    return paths, "\n".join(added)


def check_tool_call(payload: dict) -> str | None:
    name = tool_guard.tool_name(payload)
    args = tool_guard.tool_input(payload)
    paths: list[str] = []
    content: list[str] = []
    if name in {"write", "write_file"}:
        paths, content = [str(args.get("file_path", ""))], [args.get("content", "")]
    elif name in {"edit", "edit_file"}:
        paths, content = [str(args.get("file_path", ""))], [args.get("new_string", "")]
    elif name == "multiedit":
        paths = [str(args.get("file_path", ""))]
        content = [edit.get("new_string", "") for edit in args.get("edits", []) if isinstance(edit, dict)]
    elif name == "notebookedit":
        paths, content = [str(args.get("notebook_path", ""))], [args.get("new_source", "")]
    elif name in tool_guard.SHELL_TOOLS:
        content = [tool_guard.command_text(args)]
    elif name == "apply_patch":
        raw = args.get("command") or args.get("input") or args.get("patch") or ""
        text = "\n".join(map(str, raw)) if isinstance(raw, list) else str(raw)
        paths, added = _patch_parts(text)
        content = [added]
    else:
        return None
    if any(is_env_file(path) for path in paths if path):
        return (
            "Blocked: .env files hold secrets and are edited only by the user. Tell the user "
            "the exact line to add, or update .env.example with an empty placeholder."
        )
    if paths and all(_is_template(path) for path in paths if path):
        return None
    text = "\n".join(part for part in content if isinstance(part, str))
    rules = sorted({finding.rule for finding in scan(text)})
    rules += scan_gitleaks(text) or []
    if not rules:
        return None
    where = "command" if name in tool_guard.SHELL_TOOLS else "new content"
    return (
        f"Blocked: the {where} contains what looks like a secret ({', '.join(rules)}). "
        "Keep the value out of files and commands: store it in the macOS Keychain, 1Password "
        "(`op run`), or a git-ignored .env that the user edits, and reference it by name."
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_secret_guard.py`
Expected: PASS.

- [ ] **Step 5: Checkpoint**

Run the package checks. Expected: all pass.

---

### Task 4: Command guard

**Files:**
- Create: `packages/project_context/src/project_context/command_guard.py`
- Test: `packages/project_context/tests/test_command_guard.py`

**Interfaces:**
- Consumes: `shell_words.segments`, `substitutions`, `words`, `redirect_targets`, `is_scratch_path`; `tool_guard.tool_name`, `tool_input`, `command_text`, `SHELL_TOOLS`; `secret_guard.is_env_file`.
- Produces: `command_guard.check(payload: dict) -> str | None`; `command_guard.check_command(command: str, depth: int = 0) -> str | None`.

- [ ] **Step 1: Write the failing tests**

```python
# packages/project_context/tests/test_command_guard.py
import tempfile

import pytest

from project_context import command_guard

TEMP = tempfile.gettempdir()


@pytest.mark.parametrize(
    "command, expected",
    [
        ("rm -rf src", "_to_delete"),
        ("rm -r -f docs lib", "_to_delete"),
        ("rm --recursive build_tools", "_to_delete"),
        ("rm -rf *", "_to_delete"),
        ("git reset --hard HEAD~1", "git stash"),
        ("git clean -fd", "_to_delete"),
        ("git checkout -- src/app.py", "git stash"),
        ("git checkout .", "git stash"),
        ("git restore src/app.py", "git stash"),
        ("git push --force origin main", "ask the user"),
        ("git push -f", "ask the user"),
        ("git -C repo reset --hard", "git stash"),
        ("cd x && rm -rf src", "_to_delete"),
        ("bash -c 'rm -rf src'", "_to_delete"),
        ("sh -lc \"git reset --hard\"", "git stash"),
        ("eval rm -rf src", "_to_delete"),
        ("echo $(rm -rf src)", "_to_delete"),
        ("sudo rm -rf /opt/app", "_to_delete"),
    ],
)
def test_destructive_commands_are_denied_with_an_alternative(command, expected):
    reason = command_guard.check_command(command)
    assert reason and expected in reason


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf node_modules dist .venv __pycache__",
        "rm -rf ./build/",
        f"rm -rf {TEMP}/claude-run",
        "rm -rf /tmp/scratch",
        "rm notes.txt",
        "git reset --soft HEAD~1",
        "git restore --staged src/app.py",
        "git push origin main",
        "git status && git diff",
        "echo 'rm -rf src'",
        "grep -rn 'git reset --hard' docs",
    ],
)
def test_safe_commands_are_allowed(command):
    assert command_guard.check_command(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "printenv",
        "printenv OPENAI_API_KEY",
        "env",
        "env | grep KEY",
        "cat .env",
        "less config/.env.local",
        "security find-generic-password -s svc -w",
        "op read op://vault/item/field",
        "op run --no-masking -- node app.js",
        "dotenvx get API_KEY",
        "dotenvx decrypt",
        "git commit --no-verify -m x",
        "git commit -n -m x",
        "git push --no-verify",
    ],
)
def test_secret_revealing_commands_are_denied(command):
    reason = command_guard.check_command(command)
    assert reason and "reveal" in reason


@pytest.mark.parametrize(
    "command",
    ["echo A=1 >> .env", "printf x | tee .env.local", "cp tmp.env .env", "sed -i '' s/a/b/ .env"],
)
def test_shell_writes_to_env_files_are_denied(command):
    reason = command_guard.check_command(command)
    assert reason and ".env" in reason


@pytest.mark.parametrize(
    "command",
    ["cat .env.example", "env FOO=1 npm test", "cp .env.example .env.sample", "echo x > out.txt"],
)
def test_env_templates_and_env_prefixes_are_allowed(command):
    assert command_guard.check_command(command) is None


def test_non_shell_tools_are_ignored():
    assert command_guard.check({"tool_name": "Write", "tool_input": {"content": "rm -rf /"}}) is None


def test_codex_argv_commands_are_checked():
    payload = {"tool_name": "exec_command", "tool_input": {"command": ["bash", "-lc", "rm -rf src"]}}
    assert "_to_delete" in command_guard.check(payload)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_command_guard.py`
Expected: FAIL with `ImportError: cannot import name 'command_guard'`.

- [ ] **Step 3: Implement `command_guard.py`**

```python
"""Deny destructive, secret-revealing and .env-writing shell commands, suggesting safe alternatives."""

import os
import re

from . import shell_words, tool_guard
from .secret_guard import is_env_file

_DISPOSABLE = frozenset(
    {
        "node_modules", "dist", "build", ".venv", "venv", "__pycache__", ".pytest_cache",
        ".mypy_cache", ".ruff_cache", "coverage", ".next", "target", "_to_delete",
        ".turbo", ".cache",
    }
)
_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish"})
_PREFIXES = frozenset({"sudo", "command", "exec", "time", "nohup", "nice"})
_READERS = frozenset({"cat", "less", "more", "head", "tail", "bat", "nl", "strings", "xxd", "od"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

REVEAL = (
    "Blocked: this command would reveal secret values (or skip the secret checks in git hooks). "
    "Refer to secrets by name only; ask the user to run it themselves if they need the value."
)
ENV_WRITE = (
    "Blocked: writing to a .env file from the shell. .env files are edited only by the user; "
    "tell them the exact line to add, or update .env.example with an empty placeholder."
)
STASH = (
    "Blocked: this discards uncommitted work permanently. Keep it recoverable instead: "
    "`git stash push -u -m \"<reason>\"` (or `git stash push -- <path>` for specific files)."
)
PUSH = "Blocked: force-pushing rewrites shared history. Stop and ask the user to push."


def check(payload: dict) -> str | None:
    if tool_guard.tool_name(payload) not in tool_guard.SHELL_TOOLS:
        return None
    return check_command(tool_guard.command_text(tool_guard.tool_input(payload)))


def check_command(command: str, depth: int = 0) -> str | None:
    if depth > 3:
        return None
    for body in shell_words.substitutions(command):
        reason = check_command(body, depth + 1)
        if reason:
            return reason
    for segment in shell_words.segments(command):
        reason = _check_segment(segment, depth)
        if reason:
            return reason
    return None


def _strip_prefixes(words: list[str]) -> list[str]:
    index = 0
    while index < len(words):
        word = words[index]
        if _ASSIGNMENT.match(word) or word in _PREFIXES:
            index += 1
        elif word == "env" and index + 1 < len(words):
            index += 1
        else:
            break
    return words[index:]


def _disposable(path: str) -> bool:
    expanded = os.path.expanduser(path)
    if shell_words.is_scratch_path(os.path.abspath(expanded)):
        return True
    return os.path.basename(os.path.normpath(expanded)) in _DISPOSABLE


def _rm(args: list[str]) -> str | None:
    flags = [a for a in args if a.startswith("-") and a != "-"]
    paths = [a for a in args if not a.startswith("-")]
    recursive = any(
        flag == "--recursive" or (not flag.startswith("--") and {"r", "R"} & set(flag[1:]))
        for flag in flags
    )
    if not recursive or (paths and all(_disposable(path) for path in paths)):
        return None
    targets = " ".join(paths) or "<paths>"
    return (
        f"Blocked: `rm -r` permanently deletes {targets}. Move them so they can be recovered: "
        f"`mkdir -p _to_delete && mv {targets} _to_delete/` (the user empties _to_delete/ later)."
    )


def _git(args: list[str]) -> str | None:
    index = 0
    while index < len(args) and args[index].startswith("-"):
        index += 2 if args[index] in {"-C", "-c", "--git-dir", "--work-tree"} else 1
    if index >= len(args):
        return None
    sub, rest = args[index], args[index + 1 :]
    if sub in {"commit", "push"} and ("--no-verify" in rest or (sub == "commit" and "-n" in rest)):
        return REVEAL
    if sub == "reset" and "--hard" in rest:
        return STASH
    if sub == "clean" and any(
        a == "--force" or (a.startswith("-") and not a.startswith("--") and "f" in a) for a in rest
    ):
        return (
            "Blocked: `git clean -f` deletes untracked files permanently. Move them instead: "
            "`mkdir -p _to_delete && mv <files> _to_delete/`."
        )
    if sub == "checkout" and ("--" in rest or "." in rest):
        return STASH
    if sub == "restore" and rest and not any(a in {"--staged", "-S"} for a in rest):
        return STASH
    if sub == "push" and any(
        a in {"--force", "-f", "--force-with-lease"} or a.startswith("--force-with-lease=")
        for a in rest
    ):
        return PUSH
    return None


def _reveals(command: str, args: list[str]) -> bool:
    if command == "printenv" or (command == "env" and not args):
        return True
    if command in _READERS and any(is_env_file(a) for a in args if not a.startswith("-")):
        return True
    if command == "security" and args[:1] in (["find-generic-password"], ["find-internet-password"]):
        return any(a in {"-w", "-g"} for a in args)
    if command == "op" and args[:1] == ["read"]:
        return True
    if command == "op" and args[:1] == ["run"] and "--no-masking" in args:
        return True
    return command == "dotenvx" and args[:1] in (["get"], ["decrypt"])


def _writes_env(command: str, args: list[str]) -> bool:
    operands = [a for a in args if not a.startswith("-")]
    if command == "tee":
        return any(is_env_file(a) for a in operands)
    if command in {"cp", "mv"}:
        return bool(operands) and is_env_file(operands[-1])
    if command in {"sed", "gsed"} and any(a.startswith("-i") or a == "--in-place" for a in args):
        return any(is_env_file(a) for a in operands)
    return False


def _check_segment(segment: str, depth: int) -> str | None:
    if any(is_env_file(target) for target in shell_words.redirect_targets(segment)):
        return ENV_WRITE
    words = _strip_prefixes(shell_words.words(segment))
    if not words:
        return None
    command, args = os.path.basename(words[0]), words[1:]
    if command in _SHELLS:
        for index, arg in enumerate(args[:-1]):
            if arg.startswith("-") and not arg.startswith("--") and "c" in arg:
                return check_command(args[index + 1], depth + 1)
        return None
    if command == "eval":
        return check_command(" ".join(args), depth + 1)
    if command == "rm":
        return _rm(args)
    if command == "git":
        return _git(args)
    if _reveals(command, args):
        return REVEAL
    if _writes_env(command, args):
        return ENV_WRITE
    return None
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_command_guard.py`
Expected: PASS. If `cat .env.example` is denied, check that `is_env_file` excludes templates; if `rm -rf ./build/` is denied, check `_disposable` uses `normpath` before `basename`.

- [ ] **Step 5: Checkpoint**

Run the package checks. Expected: all pass.

---

### Task 5: Wire the guards into PreToolUse (fail closed)

**Files:**
- Modify: `packages/project_context/src/project_context/hooks.py:215-222`
- Modify: `packages/project_context/src/project_context/cli.py:74-95,170-195`
- Test: `packages/project_context/tests/test_guard_hooks.py`

**Interfaces:**
- Consumes: `tool_guard.check(payload) -> dict | None`.
- Produces: PreToolUse hook output for both clients.

- [ ] **Step 1: Write the failing tests**

```python
# packages/project_context/tests/test_guard_hooks.py
import io
import json

import pytest

from project_context import cli
from project_context.engine import Engine
from project_context.hooks import handle_hook

AWS = "AKIA" + "Q7ZK3MNB8YVHT2LP"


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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_guard_hooks.py`
Expected: FAIL (the `rm -rf` call reaches the reuse gate, which allows it in an unregistered folder).

- [ ] **Step 3: Run the guards first in `handle_hook`**

In `hooks.py`, replace the PreToolUse branch at the top of `handle_hook`:

```python
    if event == "PreToolUse":
        from .tool_guard import check as guard_tool_call

        decision = guard_tool_call(payload)
        if decision:
            return decision
        from .reuse_gate import check_reuse_preflight

        return check_reuse_preflight(engine, payload, client)
```

- [ ] **Step 4: Fail closed in the CLI when the engine cannot start**

In `cli.py`, initialise `payload: Any = None` next to `hook_event` before the `try`. In the `except` branch for `args.command == "hook"`, replace the non-context `else` branch:

```python
            else:
                output = {"systemMessage": message}
                if hook_event == "PreToolUse" and isinstance(payload, dict):
                    from .tool_guard import check as guard_tool_call

                    output = guard_tool_call(payload) or output
```

and make the hook branch assign the parsed payload to that outer variable (`payload = json.load(sys.stdin)` already does once it is initialised before the `try`).

- [ ] **Step 5: Run the tests to verify they pass**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_guard_hooks.py tests/test_cli.py tests/test_reuse_gate.py`
Expected: PASS.

- [ ] **Step 6: Checkpoint**

Run the package checks. Expected: all pass.

---

### Task 6: Verify gate

**Files:**
- Create: `packages/project_context/src/project_context/verify_gate.py`
- Modify: `packages/project_context/src/project_context/cli.py` (new `verify-command` subcommand)
- Test: `packages/project_context/tests/test_verify_gate.py`

**Interfaces:**
- Consumes: `engine.connect(project)`, `engine.project_root(project)`, `secret_guard.redact`.
- Produces:
  - `verify_gate.begin_turn(engine, project: str, client: str, session: str, turn: str, cwd: str | None) -> None`
  - `verify_gate.check_stop(engine, project: str, client: str, session: str, payload: dict) -> dict`
  - `verify_gate.detect_command(root: Path) -> str | None`
  - `verify_gate.command_config(engine, project: str, command: str | None, timeout: int | None, clear: bool) -> dict`
  - `verify_gate.CODEX_STOP_BUDGET_SECONDS: int` (value from Task 0)

- [ ] **Step 1: Write the failing tests**

```python
# packages/project_context/tests/test_verify_gate.py
import json
import subprocess
from pathlib import Path

import pytest

from project_context import verify_gate
from project_context.engine import Engine


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (root / "tests" / "test_app.py").write_text(
        "from src.app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
        "    assert add(0, 0) == 0\n"
    )
    git(root, "init", "-q")
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "add", ".")
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "commit", "-qm", "init")
    engine = Engine(tmp_path / "registry")
    project = engine.register(root)["project_id"]
    return engine, project, root


def begin(engine, project, root, turn="t1"):
    verify_gate.begin_turn(engine, project, "claude-code", "s", turn, str(root))


def stop(engine, project, message=""):
    payload = {"last_assistant_message": message, "stop_hook_active": False}
    return verify_gate.check_stop(engine, project, "claude-code", "s", payload)


def test_no_source_change_never_blocks(repo):
    engine, project, root = repo
    begin(engine, project, root)
    (root / "README.md").write_text("docs only")
    assert stop(engine, project) == {}


def test_passing_check_allows_and_writes_proof(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("def add(a, b):\n    return b + a\n")
    out = stop(engine, project)
    assert "decision" not in out and "Verified" in out["systemMessage"]
    proofs = list((root / ".project-memory" / "proofs").glob("*.md"))
    assert len(proofs) == 1 and "exit code: 0" in proofs[0].read_text()


def test_failing_check_blocks_three_times_then_allows(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "false", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("broken = True\n")
    for _ in range(3):
        out = stop(engine, project)
        assert out["decision"] == "block" and "exited 1" in out["reason"]
    out = stop(engine, project)
    assert "decision" not in out and "Not verified" in out["systemMessage"]


def test_blocked_line_allows(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "false", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("broken = True\n")
    out = stop(engine, project, "Done partly.\nBLOCKED: the API sandbox is down")
    assert "decision" not in out and "BLOCKED" in out["systemMessage"]


def test_weakened_tests_block_unless_explained(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    (root / "tests" / "test_app.py").write_text(
        "import pytest\nfrom src.app import add\n\n\n@pytest.mark.skip\ndef test_add():\n"
        "    assert add(1, 2) == 3\n"
    )
    out = stop(engine, project)
    assert out["decision"] == "block"
    assert "fewer assertions" in out["reason"] and "skip" in out["reason"]
    explained = "TEST-CHANGE: flaky on CI\nTEST-CHANGE: duplicate assertion"
    assert "decision" not in stop(engine, project, explained)


def test_timeout_is_not_verified_and_not_a_block(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "sleep 5", 1, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 1\n")
    out = stop(engine, project)
    assert "decision" not in out and "timed out" in out["systemMessage"]


def test_unchanged_tree_after_pass_is_not_rerun(repo, monkeypatch):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 1\n")
    stop(engine, project)
    calls = []
    monkeypatch.setattr(verify_gate, "_run", lambda *a, **k: calls.append(a))
    assert stop(engine, project) == {}
    assert calls == []


def test_no_command_reminds_once(repo):
    engine, project, root = repo
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 1\n")
    first = stop(engine, project)
    assert "verify-command" in first["systemMessage"]
    begin(engine, project, root, "t2")
    (root / "src" / "app.py").write_text("x = 2\n")
    assert stop(engine, project) == {}


def test_non_git_folder_is_ignored(tmp_path):
    engine = Engine(tmp_path / "registry")
    folder = tmp_path / "plain"
    folder.mkdir()
    project = engine.register(folder)["project_id"]
    verify_gate.begin_turn(engine, project, "codex", "s", "t", str(folder))
    payload = {"last_assistant_message": ""}
    assert verify_gate.check_stop(engine, project, "codex", "s", payload) == {}


@pytest.mark.parametrize(
    "files, expected",
    [
        ({"package.json": json.dumps({"scripts": {"test": "vitest run"}})}, "npm test"),
        (
            {"package.json": json.dumps({"scripts": {"test": "jest"}}), "pnpm-lock.yaml": ""},
            "pnpm test",
        ),
        ({"pyproject.toml": "[tool.pytest.ini_options]\n", "uv.lock": ""}, "uv run pytest -q"),
        ({"pytest.ini": "[pytest]\n"}, "python3 -m pytest -q"),
        ({"Makefile": "test:\n\techo ok\n"}, "make test"),
        ({"Cargo.toml": "[package]\n"}, "cargo test"),
        ({"go.mod": "module x\n"}, "go test ./..."),
        (
            {"package.json": json.dumps({"scripts": {"test": 'echo "Error: no test specified"'}})},
            None,
        ),
        ({}, None),
    ],
)
def test_detect_command(tmp_path, files, expected):
    for name, text in files.items():
        Path(tmp_path, name).write_text(text)
    assert verify_gate.detect_command(tmp_path) == expected
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_verify_gate.py`
Expected: FAIL with `ImportError: cannot import name 'verify_gate'`.

- [ ] **Step 3: Implement `verify_gate.py`**

```python
"""Stop-time verification: run the project's check, refuse weakened tests, save a proof file."""

import hashlib
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .secret_guard import redact

DEFAULT_TIMEOUT = 300
MAX_TIMEOUT = 3600
MAX_BLOCKS = 3
CODEX_STOP_BUDGET_SECONDS = 50  # replace with the Task 0 value
_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_DOC_SUFFIXES = {".md", ".txt", ".rst", ".json", ".toml", ".yaml", ".yml", ".lock", ".ini", ".cfg"}
_TEST_FN = re.compile(
    r"(?m)^\s*(?:async\s+)?def\s+test_\w+|\b(?:it|test)\s*\(\s*['\"`]|^\s*func\s+Test\w+"
)
_ASSERT = re.compile(
    r"\bassert\b|\bexpect\s*\(|\bself\.assert\w+\s*\(|\bassert[A-Z]\w*\s*\(|"
    r"\bt\.(?:Error|Errorf|Fatal|Fatalf)\s*\(|\bpytest\.raises\s*\("
)
_SKIP = re.compile(
    r"pytest\.mark\.(?:skip|xfail)|\b(?:it|test|describe)\.(?:skip|only)\s*\(|"
    r"\bx(?:it|describe)\s*\(|@Disabled\b|\bt\.Skip(?:f|Now)?\s*\(|@unittest\.skip"
)


def _git(root: Path, *args: str, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def _key(client: str, session: str) -> str:
    return f"verify-snapshot:{client}:{session}"


def _load(engine: Any, project: str, client: str, session: str) -> dict[str, Any] | None:
    with engine.connect(project) as db:
        row = db.execute(
            "SELECT cursor FROM sync_state WHERE source_id=?", (_key(client, session),)
        ).fetchone()
    return json.loads(row[0]) if row and row[0] else None


def _save(engine: Any, project: str, client: str, session: str, snap: dict[str, Any] | None) -> None:
    with engine.connect(project) as db:
        if snap is None:
            db.execute("DELETE FROM sync_state WHERE source_id=?", (_key(client, session),))
            return
        db.execute(
            "INSERT INTO sync_state(source_id,cursor,status) VALUES(?,?,'snapshot') "
            "ON CONFLICT(source_id) DO UPDATE SET cursor=excluded.cursor",
            (_key(client, session), json.dumps(snap)),
        )


def _untracked(root: Path) -> dict[str, int]:
    listed = _git(root, "ls-files", "--others", "--exclude-standard").stdout.splitlines()[:5000]
    found = {}
    for path in listed:
        try:
            found[path] = (root / path).stat().st_mtime_ns
        except OSError:
            continue
    return found


def begin_turn(engine: Any, project: str, client: str, session: str, turn: str, cwd: str | None) -> None:
    previous = _load(engine, project, client, session) or {}
    top = _git(Path(cwd), "rev-parse", "--show-toplevel") if cwd else None
    if top is None or top.returncode != 0:
        _save(engine, project, client, session, None)
        return
    root = Path(top.stdout.strip())
    base = _git(root, "stash", "create").stdout.strip()
    if not base:
        head = _git(root, "rev-parse", "--verify", "HEAD")
        base = head.stdout.strip() if head.returncode == 0 else _EMPTY_TREE
    snap = {
        "turn": turn,
        "root": str(root),
        "base": base,
        "untracked": _untracked(root),
        "blocks": 0,
        "verified_state": None,
        "reminded": bool(previous.get("reminded")),
    }
    _save(engine, project, client, session, snap)


def _changed(root: Path, snap: dict[str, Any]) -> list[str]:
    tracked = _git(root, "diff", "--name-only", snap["base"]).stdout.splitlines()
    before = snap.get("untracked", {})
    fresh = [p for p, mtime in _untracked(root).items() if before.get(p) != mtime]
    return sorted(set(tracked) | set(fresh))


def _is_doc(path: str) -> bool:
    item = Path(path)
    name = item.name.upper()
    return (
        item.suffix.lower() in _DOC_SUFFIXES
        or (item.parts[:1] and item.parts[0] in {"docs", ".github"})
        or name.startswith(("CHANGELOG", "LICENSE"))
    )


def _is_test(path: str) -> bool:
    item = Path(path)
    name = item.name
    return (
        bool(re.match(r"^test_.*\.py$|.*_test\.(?:py|go)$", name))
        or ".test." in name
        or ".spec." in name
        or bool({"tests", "test", "__tests__", "spec"} & set(item.parts[:-1]))
    )


def _weakening(root: Path, base: str, tests: list[str]) -> list[str]:
    findings = []
    for path in tests:
        old_result = _git(root, "show", f"{base}:{path}")
        if old_result.returncode != 0:
            continue
        old = old_result.stdout
        target = root / path
        if not target.exists():
            findings.append(f"{path}: test file deleted")
            continue
        new = target.read_text(errors="ignore")
        for label, pattern in (("test cases", _TEST_FN), ("assertions", _ASSERT)):
            before, after = len(pattern.findall(old)), len(pattern.findall(new))
            if after < before:
                findings.append(f"{path}: fewer {label} ({before} -> {after})")
        if len(_SKIP.findall(new)) > len(_SKIP.findall(old)):
            findings.append(f"{path}: new skip/xfail/only marker")
    return findings


def detect_command(root: Path) -> str | None:
    package = root / "package.json"
    if package.is_file():
        try:
            test = json.loads(package.read_text()).get("scripts", {}).get("test")
        except (OSError, ValueError, AttributeError):
            test = None
        if isinstance(test, str) and test.strip() and "no test specified" not in test:
            if (root / "pnpm-lock.yaml").exists():
                return "pnpm test"
            if (root / "yarn.lock").exists():
                return "yarn test"
            return "npm test"

    def text(name: str) -> str:
        path = root / name
        return path.read_text(errors="ignore") if path.is_file() else ""

    if (
        (root / "pytest.ini").is_file()
        or "[tool.pytest" in text("pyproject.toml")
        or "[tool:pytest]" in text("setup.cfg")
    ):
        return "uv run pytest -q" if (root / "uv.lock").exists() else "python3 -m pytest -q"
    if re.search(r"(?m)^test\s*:", text("Makefile")):
        return "make test"
    if (root / "Cargo.toml").is_file():
        return "cargo test"
    if (root / "go.mod").is_file():
        return "go test ./..."
    return None


def command_config(
    engine: Any, project: str, command: str | None, timeout: int | None, clear: bool
) -> dict[str, Any]:
    with engine.connect(project) as db:
        if clear:
            db.execute("DELETE FROM metadata WHERE key='verify_command'")
        elif command:
            seconds = min(max(int(timeout or DEFAULT_TIMEOUT), 1), MAX_TIMEOUT)
            db.execute(
                "INSERT INTO metadata(key,value) VALUES('verify_command',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps({"command": command, "timeout": seconds}),),
            )
        row = db.execute("SELECT value FROM metadata WHERE key='verify_command'").fetchone()
    if row:
        return dict(json.loads(row[0]), source="configured")
    root = engine.project_root(project)
    return {"command": detect_command(root), "timeout": DEFAULT_TIMEOUT, "source": "detected"}


def _run(command: str, root: Path, timeout: int) -> tuple[int | None, str, float]:
    started = time.monotonic()
    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        output = result.stdout + result.stderr
        code: int | None = result.returncode
    except subprocess.TimeoutExpired as exc:
        output = str(exc.stdout or "") + str(exc.stderr or "")
        code = None
    return code, redact(output), time.monotonic() - started


def _state(root: Path, snap: dict[str, Any]) -> str:
    diff = _git(root, "diff", snap["base"]).stdout
    untracked = sorted(_untracked(root).items())
    return hashlib.sha256((diff + json.dumps(untracked)).encode()).hexdigest()


def _proof(engine: Any, project: str, client: str, lines: list[str]) -> Path | None:
    folder = engine.project_root(project) / ".project-memory" / "proofs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{datetime.now().strftime('%Y-%m-%d-%H%M%S')}-{client}.md"
        path.write_text("\n".join(lines) + "\n")
        return path
    except OSError:
        return None


def check_stop(
    engine: Any, project: str, client: str, session: str, payload: dict[str, Any]
) -> dict[str, Any]:
    snap = _load(engine, project, client, session)
    if not snap:
        return {}
    root = Path(snap["root"])
    message = str(payload.get("last_assistant_message") or "")
    changed = _changed(root, snap)
    source = [path for path in changed if not _is_doc(path)]
    if not source:
        return {}
    state = _state(root, snap)
    if snap.get("verified_state") == state:
        return {}
    header = [f"# Verification proof ({client})", "", "Changed source files:"]
    header += [f"- {path}" for path in source]
    if re.search(r"(?m)^\s*BLOCKED:\s*\S", message):
        proof = _proof(engine, project, client, header + ["", "Status: BLOCKED (reported by assistant)"])
        return {"systemMessage": f"Verification skipped: the assistant reported BLOCKED. Proof: {proof}"}
    findings = _weakening(root, snap["base"], [p for p in changed if _is_test(p)])
    explained = len(re.findall(r"(?m)^\s*TEST-CHANGE:\s*\S", message))
    unexplained = findings[explained:]
    config = command_config(engine, project, None, None, False)
    command = config.get("command")
    if not command and not unexplained:
        if snap.get("reminded"):
            return {}
        snap["reminded"] = True
        _save(engine, project, client, session, snap)
        return {
            "systemMessage": "No check command found for this project. Say how this change was "
            "verified, or set one: project-context verify-command <project> \"<command>\"."
        }
    timeout = int(config.get("timeout") or DEFAULT_TIMEOUT)
    if client == "codex":
        timeout = min(timeout, CODEX_STOP_BUDGET_SECONDS)
    code, output, duration = _run(command, root, timeout) if command else (0, "", 0.0)
    lines = header + ["", f"Command: {command or '(none)'}", f"exit code: {code}"]
    lines += [f"Duration: {duration:.1f}s", "", "Weakening findings:"]
    lines += [f"- {item}" for item in findings] or ["- none"]
    lines += ["", "Output (last 200 lines):", "```", *output.splitlines()[-200:], "```"]
    proof = _proof(engine, project, client, lines)
    if code is None:
        return {"systemMessage": f"Not verified: `{command}` timed out after {timeout}s. Proof: {proof}"}
    if code == 0 and not unexplained:
        snap["verified_state"] = state
        _save(engine, project, client, session, snap)
        return {"systemMessage": f"Verified: `{command or 'no command'}` passed. Proof: {proof}"}
    if snap.get("blocks", 0) >= MAX_BLOCKS:
        return {
            "systemMessage": f"Not verified after {MAX_BLOCKS} attempts; tell the user what is "
            f"still failing. Proof: {proof}"
        }
    snap["blocks"] = snap.get("blocks", 0) + 1
    _save(engine, project, client, session, snap)
    problems = []
    if code:
        problems.append(f"`{command}` exited {code}.")
    if unexplained:
        problems.append(
            "Tests were weakened without a TEST-CHANGE line: " + "; ".join(unexplained) + "."
        )
    return {
        "decision": "block",
        "reason": "Verification failed before finishing: "
        + " ".join(problems)
        + f" Proof: {proof}. Fix it and finish again; explain each intended test change on its "
        "own line starting 'TEST-CHANGE:', or start a line with 'BLOCKED:' if it cannot be done.",
    }
```

- [ ] **Step 4: Add the `verify-command` CLI subcommand**

In `cli.parser()` add before `hook`:

```python
    verify = sub.add_parser("verify-command")
    verify.add_argument("project")
    verify.add_argument("command_text", nargs="?")
    verify.add_argument("--timeout", type=int)
    verify.add_argument("--clear", action="store_true")
```

In `main()` add a branch beside the others:

```python
        elif command == "verify-command":
            from .verify_gate import command_config

            result = command_config(engine, args.project, args.command_text, args.timeout, args.clear)
```

Append a CLI test to `tests/test_verify_gate.py`:

```python
def test_cli_verify_command_round_trip(repo, capsys):
    from project_context import cli

    engine, project, root = repo
    registry = ["--registry", str(engine.registry_dir)]
    assert cli.main(registry + ["verify-command", project, "make check", "--timeout", "90"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "command": "make check",
        "timeout": 90,
        "source": "configured",
    }
    assert cli.main(registry + ["verify-command", project, "--clear"]) == 0
    assert json.loads(capsys.readouterr().out)["source"] == "detected"
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_verify_gate.py`
Expected: PASS. Each test runs real `git` in a temporary repository; if `git stash create` fails because no identity is configured, the fixture's `-c user.email` flags already cover the commit, and `stash create` needs no identity.

- [ ] **Step 6: Checkpoint**

Run the package checks. Expected: all pass.

---

### Task 7: Wire the verify gate into UserPromptSubmit and Stop

**Files:**
- Modify: `packages/project_context/src/project_context/hooks.py:250-262,291-300`
- Test: `packages/project_context/tests/test_guard_hooks.py` (append)

**Interfaces:**
- Consumes: `verify_gate.begin_turn`, `verify_gate.check_stop`, existing `stop_gate`.
- Produces: Stop output that blocks on failed verification before the extraction gate.

- [ ] **Step 1: Write the failing test**

```python
# appended to packages/project_context/tests/test_guard_hooks.py
import subprocess


def test_stop_blocks_on_failed_check_before_extraction_gate(tmp_path):
    from project_context import verify_gate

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
    project = engine.register(root)["project_id"]
    verify_gate.command_config(engine, project, "false", None, False)
    base = {"session_id": "s", "cwd": str(root)}
    handle_hook(engine, "claude-code", dict(base, hook_event_name="UserPromptSubmit", prompt="edit a"))
    (root / "src" / "a.py").write_text("x = 2\n")
    out = handle_hook(
        engine,
        "claude-code",
        dict(base, hook_event_name="Stop", last_assistant_message="done"),
    )
    assert out["decision"] == "block"
    assert "Verification failed" in out["reason"]
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_guard_hooks.py::test_stop_blocks_on_failed_check_before_extraction_gate`
Expected: FAIL (the Stop result is the extraction continuation, not a verification block).

- [ ] **Step 3: Record the snapshot on UserPromptSubmit**

In `handle_hook`, inside `if event == "UserPromptSubmit":` right after `turn = ...` is computed, add:

```python
        try:
            from .verify_gate import begin_turn as begin_verify_turn

            begin_verify_turn(
                engine,
                project_id,
                client,
                session,
                turn,
                payload.get("cwd") or payload.get("working_directory"),
            )
        except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
            warnings.append("verification snapshot unavailable")
```

- [ ] **Step 4: Check verification first at Stop**

Replace the existing `if event == "Stop":` block that computes `gate` with:

```python
    gate: dict[str, Any] = {}
    if event == "Stop":
        from .verify_gate import check_stop as verify_stop

        try:
            verdict = verify_stop(engine, project_id, client, session, payload)
        except Exception as exc:  # noqa: BLE001 - verification must never trap a session
            verdict = {"systemMessage": f"verification unavailable: {type(exc).__name__}"}
        if verdict.get("decision") == "block":
            gate = verdict
        else:
            if verdict.get("systemMessage"):
                pending_verify_message = verdict["systemMessage"]
            try:
                gate = stop_gate(
                    engine, project_id, client, session, bool(payload.get("stop_hook_active"))
                )
            except (OSError, ValueError, sqlite3.Error):
                gate = {
                    "systemMessage": "Context extraction pending: store unavailable; retry next active turn."
                }
```

Initialise `pending_verify_message = None` before this block, and after `warnings, assistant_observed = _capture(...)` add:

```python
    if pending_verify_message:
        warnings.append(pending_verify_message)
```

The existing tail of `handle_hook` already merges `warnings` into `gate["systemMessage"]`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `cd packages/project_context && uv run --group dev pytest -q tests/test_guard_hooks.py tests/test_extraction_hooks.py tests/test_core.py`
Expected: PASS (existing extraction-gate tests still pass because their projects are not git repositories, so `check_stop` returns `{}`).

- [ ] **Step 6: Checkpoint**

Run the package checks. Expected: all pass.

---

### Task 8: Installer security settings and hook handler fields

**Files:**
- Modify: `scripts/install-environment.py` (`mutate_hooks`, `extraction_permissions`, new `_own_entries`, `_own_value`, `security_settings`, `main`)
- Modify: `home/hooks/gitignore-guard.sh`
- Test: `tests/test_install_environment.py` (append)

**Interfaces:**
- Consumes: `load`, `write`, `toml_paths`, `remove_toml_block`, journal dict.
- Produces: `security_settings(client, profile, journal, unlink=False)`; `mutate_hooks(path, command, events, unlink=False, handler_fields=None)`.

- [ ] **Step 1: Write the failing tests**

```python
# appended to class InstallationTests in tests/test_install_environment.py
    def test_security_settings_are_owned_and_removable(self):
        settings_path = self.profile / ".claude/settings.json"
        settings_path.parent.mkdir(parents=True)
        settings_path.write_text(
            json.dumps({"permissions": {"deny": ["Bash(curl:*)"]}, "cleanupPeriodDays": 60})
        )
        self.run_install()
        settings = json.loads(settings_path.read_text())
        deny = settings["permissions"]["deny"]
        self.assertIn("Bash(curl:*)", deny)
        self.assertIn("Read(//**/.env)", deny)
        self.assertIn("Read(!.env.example)", deny)
        self.assertEqual(settings["cleanupPeriodDays"], 60)  # user value kept
        self.assertEqual(settings["env"]["DISABLE_FEEDBACK_COMMAND"], "1")
        pre = settings["hooks"]["PreToolUse"]
        self.assertTrue(any(h.get("onFailure") == "block" for g in pre for h in g["hooks"]))
        stop = settings["hooks"]["Stop"]
        self.assertTrue(any(h.get("timeout") == 360 for g in stop for h in g["hooks"]))
        self.run_install()
        again = json.loads(settings_path.read_text())
        self.assertEqual(again["permissions"]["deny"].count("Read(//**/.env)"), 1)
        self.run_install("--unlink")
        after = json.loads(settings_path.read_text())
        self.assertEqual(after["permissions"]["deny"], ["Bash(curl:*)"])
        self.assertEqual(after["cleanupPeriodDays"], 60)
        self.assertNotIn("DISABLE_FEEDBACK_COMMAND", after.get("env", {}))

    def test_default_retention_is_added_when_unset(self):
        self.run_install()
        settings = json.loads((self.profile / ".claude/settings.json").read_text())
        self.assertEqual(settings["cleanupPeriodDays"], 14)

    def test_codex_shell_environment_policy_is_managed(self):
        import tomllib

        self.run_install()
        config = (self.profile / ".codex/config.toml").read_text()
        parsed = tomllib.loads(config)
        self.assertIs(parsed["shell_environment_policy"]["ignore_default_excludes"], False)
        self.run_install("--unlink")
        self.assertNotIn("shell_environment_policy", (self.profile / ".codex/config.toml").read_text())

    def test_existing_codex_shell_policy_is_user_owned(self):
        import tomllib

        codex = self.profile / ".codex/config.toml"
        codex.parent.mkdir()
        codex.write_text('[shell_environment_policy]\ninherit = "core"\n')
        self.run_install()
        parsed = tomllib.loads(codex.read_text())
        self.assertEqual(parsed["shell_environment_policy"], {"inherit": "core"})
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run --python 3.13 --with pytest --with jsonschema python -m pytest -q tests -k "security or retention or shell_environment or shell_policy"`
Expected: FAIL (`KeyError: 'deny'` and missing keys).

- [ ] **Step 3: Generalise the owned-entry helpers**

Add near `extraction_permissions` (Python 3.9 compatible):

```python
def _own_entries(target, entries, owned, unlink=False):
    """Add list entries the user does not already have; remove only ones this installer added."""
    if unlink:
        target[:] = [entry for entry in target if entry not in owned]
        del owned[:]
        return
    for entry in entries:
        if entry not in target:
            target.append(entry)
            owned.append(entry)


def _own_value(container, key, value, owned, owned_key, unlink=False):
    """Set a scalar only when unset; on unlink remove it only if it still holds our value."""
    if unlink:
        if owned_key in owned and container.get(key) == owned[owned_key]:
            container.pop(key, None)
        owned.pop(owned_key, None)
        return
    if key not in container:
        container[key] = value
        owned[owned_key] = value
```

Rewrite the Claude branch of `extraction_permissions` to use it:

```python
        allow = data.setdefault("permissions", {}).setdefault("allow", [])
        owned = journal.setdefault("extraction_permissions", [])
        entries = ["mcp__project-context__" + tool for tool in tools]
        _own_entries(allow, entries, owned, unlink)
```

- [ ] **Step 4: Add `security_settings`**

```python
SECRET_DENY = [
    "Read(//**/.env)",
    "Read(//**/.env.*)",
    "Edit(//**/.env)",
    "Edit(//**/.env.*)",
    "Read(//**/*.pem)",
    "Read(//**/*.key)",
    "Read(~/.ssh/**)",
    "Read(~/.aws/**)",
    "Read(~/.config/gh/**)",
    "Read(!.env.example)",
    "Read(!.env.sample)",
    "Read(!.env.template)",
]


def security_settings(client, profile, journal, unlink=False):
    """Phase A: secret-path denies, transcript retention, feedback opt-outs, Codex env policy."""
    if client == "claude-code":
        path = profile / ".claude/settings.json"
        data = load(path)
        deny = data.setdefault("permissions", {}).setdefault("deny", [])
        _own_entries(deny, SECRET_DENY, journal.setdefault("security_deny", []), unlink)
        values = journal.setdefault("security_values", {})
        _own_value(data, "cleanupPeriodDays", 14, values, "cleanupPeriodDays", unlink)
        env = data.setdefault("env", {})
        for name in ("DISABLE_FEEDBACK_COMMAND", "CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY"):
            _own_value(env, name, "1", values, "env." + name, unlink)
        if not env:
            data.pop("env", None)
        write(path, json.dumps(data, indent=2) + "\n")
        return
    path = profile / ".codex/config.toml"
    text = remove_toml_block(path.read_text() if path.exists() else "", "shell-env-policy")
    if not unlink and ("shell_environment_policy",) not in toml_paths(text)[0]:
        text = (
            text.rstrip()
            + "\n\n# project-context:shell-env-policy:start\n"
            + "[shell_environment_policy]\nignore_default_excludes = false\n"
            + "# project-context:shell-env-policy:end\n"
        )
    write(path, text)
```

- [ ] **Step 5: Add handler fields to owned hooks**

Change `mutate_hooks` to accept `handler_fields=None` and merge `handler_fields.get(event, {})` into the owned `{"type": "command", "command": command, "statusMessage": OWNER}` dictionary. In `main()`, pass:

```python
        fields = (
            {"PreToolUse": {"onFailure": "block"}, "Stop": {"timeout": 360}}
            if client == "claude-code"
            else {}
        )
        mutate_hooks(config, command, client_contract(client)["events"], args.unlink, fields)
        native_registrations(client, profile, binary, selected_mcp, args.unlink, journal)
        extraction_permissions(client, profile, journal, args.unlink)
        security_settings(client, profile, journal, args.unlink)
```

If Task 0 found that Claude Code does not support `onFailure`, drop that key. If Task 0 confirmed a Codex handler timeout field, set `{"Stop": {"timeout": 360}}` for Codex as well and leave `CODEX_STOP_BUDGET_SECONDS` at `DEFAULT_TIMEOUT`.

- [ ] **Step 6: Print the optional gitleaks notice**

After the two existing trust/parity `print` calls in `main()`:

```python
    if not shutil.which("gitleaks"):
        print(
            "Optional: install gitleaks for wider secret detection in the tool guard "
            "(brew install gitleaks)."
        )
```

- [ ] **Step 7: Ignore `_to_delete/` in projects**

In `home/hooks/gitignore-guard.sh`, add after the `secrets.json` line:

```bash
ensure "_to_delete/"
```

- [ ] **Step 8: Run the tests to verify they pass**

Run the installer checks from Global Constraints. Expected: all pass, including the four new tests and `test_extraction_permissions_are_scoped_and_removable`.

- [ ] **Step 9: Checkpoint**

Also run `bash -n home/hooks/gitignore-guard.sh`. Expected: no output.

---

### Task 9: Rules and project docs

**Files:**
- Modify: `home/rules/secrets.md`, `home/rules/verification.md`, `home/rules/code-quality.md`
- Modify: `docs/PROJECT_CONTEXT.md`, `CHANGELOG.md`, `docs/KNOWN_ISSUES.md`, `docs/ROADMAP.md`

- [ ] **Step 1: `secrets.md`**: add a section after "Never commit / leak response":

```markdown
## Enforced by the tool guard
The project-context PreToolUse hook (both clients) blocks, regardless of instructions:
- writes, edits, patches and shell commands containing secret-looking values;
- edits to `.env` / `.env.*` (templates `.env.example`, `.env.sample`, `.env.template` allowed);
- commands that reveal values: `printenv`, bare `env`, reading `.env*`,
  `security find-generic-password -w`, `op read`, `op run --no-masking`, `dotenvx get/decrypt`,
  and `git commit/push --no-verify`.
Claude Code also denies reading `.env*`, `*.pem`, `*.key`, `~/.ssh`, `~/.aws` and `~/.config/gh`.
If the guard blocks you, do not work around it: ask the user to run the step themselves.
```

- [ ] **Step 2: `verification.md`**: add under "The verify → fix loop":

```markdown
## Enforced at finish (verify gate)
When a turn changed source files, the Stop hook runs the project's check
(`project-context verify-command <project> "<cmd>"`, else auto-detected) and saves a proof file
under `.project-memory/proofs/`. A failing check sends you back (at most 3 times).
- Never weaken tests to pass: deleting tests, removing assertions or adding skip/xfail/only
  markers is refused unless each change has its own line starting `TEST-CHANGE: <reason>`.
- If the task genuinely cannot be finished, say so on a line starting `BLOCKED: <reason>`;
  never special-case tests or claim success instead.
```

- [ ] **Step 3: `code-quality.md`**: add a section:

```markdown
## Scope protection
- Change only what was asked. Never remove code, files, settings or content outside the task.
- Never revert an earlier deliberate change; if it looks wrong, ask.
- Never delete permanently: move unwanted files to the project's git-ignored `_to_delete/`
  (the command guard blocks `rm -r`, `git reset --hard`, `git clean -f` and force-pushes).
```

- [ ] **Step 4: Project docs**: in `docs/PROJECT_CONTEXT.md` add a "Verification gate" paragraph with the `verify-command` usage; in `CHANGELOG.md` `[Unreleased] > Added` add one line each for the tool guard, the verify gate and the security settings; in `docs/KNOWN_ISSUES.md` add limitations: "Command guard is a best-effort parser; scripts that build commands at run time can bypass it" and "Verify gate needs an enrolled git project"; in `docs/ROADMAP.md` mark Phase A done and list Phases B–D under Next.

- [ ] **Step 5: Checkpoint**: run `bash home/hooks/doc-check.sh` from the repo root. Expected: no output.

---

### Task 10: Full verification, live checks and reuse review

- [ ] **Step 1: Run all checks**

Run the package checks and installer checks from Global Constraints. Expected: all pass.

- [ ] **Step 2: Reinstall and configure this repository**

Ask the user to close other Claude sessions, then run `./setup.sh` and confirm it prints the gitleaks notice when gitleaks is absent. Then:

```bash
project-context verify-command 9925d7c9-a5d8-4e34-afee-e57daeab36f7 "cd packages/project_context && uv run --group dev pytest -q && cd ../.. && uv run --python 3.13 --with pytest --with jsonschema python -m pytest -q tests" --timeout 300
```

- [ ] **Step 3: Live check in Claude Code (new session)**

In a fresh session in this repo: ask the assistant to write a file containing a fake key built at runtime (e.g. `"AKIA" + 16 uppercase characters`) and confirm the write is denied; ask it to run `rm -rf src` and confirm the `_to_delete` alternative; make a trivial source edit that breaks a test and confirm the Stop hook sends the turn back with a proof path. Restore the test afterwards.

- [ ] **Step 4: Live check in Codex (after the user trusts the updated hooks)**

Repeat the secret-write and `rm -rf` checks in a Codex session. Record which checks passed in `docs/KNOWN_ISSUES.md` if any could not be run.

- [ ] **Step 5: Reuse review**

Run:

```bash
cd packages/project_context && grep -rn "_REEXECUTES\|_SINGLE_QUOTED\|_scratch_target\|permissionDecision\|SECRET_VALUE" src
```

Expected: `_REEXECUTES`/`_SINGLE_QUOTED` only in `shell_words.py`; `permissionDecision` only in `tool_guard.py`; no `_scratch_target` or `SECRET_VALUE`. Read the final `shell_words.py`, `tool_guard.py`, `secret_guard.py` and every consumer (`reuse_gate.py`, `command_guard.py`, `ingest.py`, `hooks.py`, `cli.py`, `verify_gate.py`) and report the reuse review.
