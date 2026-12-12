"""One secret rule set for tool guards and memory redaction. Never returns secret values."""

import math
import re
import shutil
import subprocess
from typing import NamedTuple

from . import tool_guard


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
# One vocabulary of secret-bearing names: assignments in text here, dict keys in ingest.redact.
SECRET_KEY_WORDS = (
    r"password",
    r"passwd",
    r"secret[_-]?key",
    r"client[_-]?secret",
    r"secret",
    r"access[_-]?token",
    r"auth[_-]?token",
    r"token",
    r"api[_-]?key",
    r"apikey",
    r"access[_-]?key",
    r"private[_-]?key",
    r"authorization",
    r"credentials?",
)
SECRET_KEY = re.compile("|".join(SECRET_KEY_WORDS), re.IGNORECASE)
_ASSIGNED = re.compile(
    r"""(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9]+[_-])*"""
    r"(?:" + "|".join(SECRET_KEY_WORDS) + r")\b"
    r"""["']?\s*[:=]\s*"""
    r"""(?:"([^"]*)"|'([^']*)'|((?:(?:basic|bearer|token)\s+)?[^\s"',;}]+))"""
)
# An auth scheme is not part of the secret: "Bearer $TOKEN" is an env reference.
_SCHEME = re.compile(r"(?i)^\s*(?:basic|bearer|token)\s+")
_SHORT_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{4,}")
_CODE_PREFIXES = ("self.", "settings.", "os.", "config.")
_CODE_CHAIN = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+$|^[A-Za-z]+(?:_[A-Za-z]+)+$"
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


def _code_like(value: str) -> bool:
    return "(" in value or value.startswith(_CODE_PREFIXES) or bool(_CODE_CHAIN.match(value))


def entropy(value: str) -> float:
    """Shannon entropy in bits per character (shared by secret scan and memory dedupe)."""
    counts = {char: value.count(char) for char in set(value)}
    return -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())


def _union(found: list[Finding]) -> list[Finding]:
    """Merge overlapping or touching findings into one span named by the earliest rule.

    Strict redaction must cover every character any rule claims: keeping only the first
    of two overlapping findings (say a short bearer match inside a longer assigned value)
    would leave the rest of the secret in the redacted text.
    """
    merged: list[tuple[int, Finding]] = []
    for priority, finding in sorted(enumerate(found), key=lambda item: item[1].start):
        if merged and finding.start <= merged[-1][1].end:
            first, last = merged[-1]
            rule = last.rule if first <= priority else finding.rule
            end = max(last.end, finding.end)
            merged[-1] = (min(first, priority), Finding(rule, last.start, end))
        else:
            merged.append((priority, finding))
    return [finding for _, finding in merged]


def scan(text: str, strict: bool = False) -> list[Finding]:
    """Block mode keeps false positives rare; strict mode is for memory redaction.

    Block mode keeps the first of overlapping findings. Strict mode returns the union of
    all overlapping or touching findings, so redaction never leaves part of a secret.
    """
    found: list[Finding] = []

    def add(rule: str, start: int, end: int) -> None:
        if strict or not any(start < other.end and other.start < end for other in found):
            found.append(Finding(rule, start, end))

    for rule, pattern in RULES:
        for match in pattern.finditer(text):
            if not _placeholder(match.group(0)):
                add(rule, match.start(), match.end())
    if strict:
        for match in _SHORT_BEARER.finditer(text):
            add("bearer-token", match.start(), match.end())
    for match in _ASSIGNED.finditer(text):
        group = next(i for i in (1, 2, 3) if match.group(i) is not None)
        value = match.group(group)
        if _placeholder(_SCHEME.sub("", value)):
            continue
        if not strict and (len(value) < 12 or entropy(value) < 3.5 or _code_like(value)):
            continue
        add("assigned-secret", match.start(group), match.end(group))
    if strict:
        return _union(found)
    return sorted(found, key=lambda finding: finding.start)


def redaction_spans(text: str) -> list[Finding]:
    """The non-overlapping spans strict redaction replaces, in order."""
    return scan(text, strict=True)


def redaction_marker(rule: str) -> str:
    return f"[REDACTED:{rule}]"


# Matches every marker redaction_marker (and the bare `[REDACTED]`) writes; the one home of the rule.
REDACTION_MARK = re.compile(r"\[REDACTED(?::[a-z-]+)?\]")


def apply_redactions(text: str, spans: list[Finding]) -> str:
    """Replace each span (non-overlapping, in order) with its redaction marker."""
    out = text
    for finding in reversed(spans):
        out = out[: finding.start] + redaction_marker(finding.rule) + out[finding.end :]
    return out


def redact(text: str) -> str:
    return apply_redactions(text, redaction_spans(text))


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


# Case-insensitive: on APFS ".ENV" is the same file as ".env".
_ENV_FILE = re.compile(r"(?:^|/)\.env(?:\.[^/]+)?$", re.IGNORECASE)
_ENV_TEMPLATE = re.compile(r"(?:^|/)\.env\.(?:example|sample|template)$", re.IGNORECASE)
_PATCH_PATH = re.compile(r"^\*\*\* (Add File|Update File|Delete File|Move to): (.+)$", re.MULTILINE)


def is_env_file(path: str) -> bool:
    path = path.strip().strip("'\"")
    return bool(_ENV_FILE.search(path)) and not _ENV_TEMPLATE.search(path)


def _is_template(path: str) -> bool:
    return bool(_ENV_TEMPLATE.search(path.strip().strip("'\"")))


def patch_text(args: dict) -> str:
    """The body of a Codex apply_patch call: tool_input.command (str or list), input or patch."""
    raw = args.get("command") or args.get("input") or args.get("patch") or ""
    return "\n".join(map(str, raw)) if isinstance(raw, list) else str(raw)


def patch_paths(text: str, include_deleted: bool = True) -> list[str]:
    """Paths named by `*** Add/Update/Delete File:` and `*** Move to:` headers."""
    return [
        path.strip()
        for kind, path in _PATCH_PATH.findall(text)
        if include_deleted or kind != "Delete File"
    ]


def _patch_parts(text: str) -> tuple[list[str], str]:
    paths = patch_paths(text, include_deleted=False)
    added = [
        line[1:]
        for line in text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    return paths, "\n".join(added)


def written(name: str, args: dict) -> tuple[list[str], list[str]]:
    """Target paths and new text of a tool in tool_guard.WRITE_TOOLS (the one owner)."""
    if name == "apply_patch":
        paths, added = _patch_parts(patch_text(args))
        return paths, [added]
    if name == "notebookedit":
        return [str(args.get("notebook_path", ""))], [args.get("new_source", "")]
    if name == "multiedit":
        edits = args.get("edits", [])
        new = [edit.get("new_string", "") for edit in edits if isinstance(edit, dict)]
        return [str(args.get("file_path", ""))], new
    field = "content" if name in {"write", "write_file"} else "new_string"
    return [str(args.get("file_path", ""))], [args.get(field, "")]


def check_tool_call(payload: dict) -> str | None:
    name = tool_guard.tool_name(payload)
    args = tool_guard.tool_input(payload)
    paths: list[str] = []
    content: list[str] = []
    if name in tool_guard.WRITE_TOOLS:
        paths, content = written(name, args)
    elif name in tool_guard.SHELL_TOOLS:
        content = [tool_guard.command_text(args)]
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
