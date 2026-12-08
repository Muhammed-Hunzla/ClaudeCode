"""Current-turn reuse-map receipts for recognized file-writing tools.

Receipt presence is a workflow checkpoint, not proof of architectural correctness.
"""

import json
import os
import re
import shlex
import tempfile
import uuid
from typing import Any

# Interpreter invocations that only run verification tools, not arbitrary code.
_VERIFY_MODULE = re.compile(r"\bpython\d*(?:\.\d+)?\s+-m\s+(?:pytest|unittest|mypy)\b")
_INTERPRETER = re.compile(r"\b(?:python\d*(?:\.\d+)?|node|perl|ruby)\b")
_REDIRECT = re.compile(r"(?<![\d&])>{1,2}(?!&)\s*(\S*)")
# Quoted text is data (search patterns, JSON receipts, messages) unless a shell
# re-executes it or it contains command substitution.
_REEXECUTES = re.compile(r"\b(?:bash|sh|zsh|dash|ksh|fish|eval|source)\b")
_SINGLE_QUOTED = re.compile(r"'[^']*'")
_DOUBLE_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
_SCRATCH_ROOTS = tuple(
    {
        os.path.realpath(root)
        for root in (tempfile.gettempdir(), "/tmp", "/private/tmp", "/var/folders")
    }
)


def _scratch_target(target: str) -> bool:
    """Redirects to /dev/null or a temp directory cannot change project source."""
    if target == "/dev/null":
        return True
    if not target.startswith("/"):
        return False
    resolved = os.path.realpath(os.path.normpath(target))
    return any(resolved == root or resolved.startswith(root + os.sep) for root in _SCRATCH_ROOTS)


def _unquoted(command: str) -> str:
    """Drop quoted literals that the shell will not execute as code."""
    stripped = _DOUBLE_QUOTED.sub(
        lambda match: match.group(0) if "$(" in match.group(0) or "`" in match.group(0) else " ",
        command,
    )
    stripped = _SINGLE_QUOTED.sub(" ", stripped)
    # A shell or eval outside the quotes runs the quoted text, so keep it for scanning.
    return command if _REEXECUTES.search(stripped) else stripped


def _may_write(payload: dict[str, Any]) -> bool:
    name = str(payload.get("tool_name", "")).lower().split("__")[-1].rsplit(".", 1)[-1]
    if name in {"write", "edit", "multiedit", "apply_patch", "write_file", "edit_file"}:
        return True
    if name not in {"bash", "exec_command", "shell", "shell_command"}:
        return False
    args = payload.get("tool_input") or payload.get("arguments") or {}
    if not isinstance(args, dict):
        return False
    # The receipt command itself needs no exemption: its JSON map is quoted data.
    command = _unquoted(str(args.get("command") or args.get("cmd") or ""))
    # Deliberately conservative for code-capable shells; read-only tools and
    # verification runs remain available. This is not an exhaustive shell security parser.
    if any(not _scratch_target(target) for target in _REDIRECT.findall(command)):
        return True
    return bool(
        re.search(r"\b(?:apply_patch|tee|touch|cp|mv|rm)\b", command)
        or _INTERPRETER.search(_VERIFY_MODULE.sub("", command))
        or re.search(r"\bsed\s+-\w*i", command)
    )


def _turn(engine: Any, project: str, client: str, session: str) -> list[str]:
    with engine.connect(project) as db:
        row = db.execute(
            "SELECT turn_id,prompt_revision FROM retrievals WHERE client=? AND session_id=? "
            "ORDER BY rowid DESC LIMIT 1",
            (client, session),
        ).fetchone()
    if row is None:
        raise ValueError("No current prompt receipt; resolve the project's prompt hook first")
    return [row[0], row[1]]


def record_preflight(
    engine: Any,
    project: str,
    client: str,
    session_id: str,
    responsibilities: str,
    shared_units: list[str],
    consumers: list[str],
    differences: str,
    inspected_paths: list[str],
    new_project: bool = False,
) -> dict[str, Any]:
    if client not in {"claude-code", "codex"} or not session_id:
        raise ValueError("Valid native client and session required")
    for text in (responsibilities, differences):
        if not isinstance(text, str) or not 12 <= len(text.strip()) <= 4000:
            raise ValueError("Describe responsibilities and differences explicitly")
    if not isinstance(new_project, bool):
        raise TypeError("new_project must be a boolean")
    for items in (shared_units, consumers):
        if not isinstance(items, list) or not 1 <= len(items) <= 32:
            raise ValueError(
                "Provide bounded nonempty lists of modules, consumers and inspected paths"
            )
        if any(not isinstance(item, str) or not item.strip() or len(item) > 500 for item in items):
            raise ValueError("Map entries must be nonempty strings")
    if (
        not isinstance(inspected_paths, list)
        or len(inspected_paths) > 32
        or any(
            not isinstance(item, str) or not item.strip() or len(item) > 500
            for item in inspected_paths
        )
    ):
        raise ValueError("Inspected paths must be a bounded list of file paths")
    root = engine.project_root(project).resolve()
    if not inspected_paths:
        generated = {".git", ".gitignore", ".project-memory", ".claude", ".codex", ".agents"}
        if not new_project or any(item.name not in generated for item in root.iterdir()):
            raise ValueError("Existing projects require inspected source paths")
    for item in inspected_paths:
        path = (root / item).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("Inspected paths must be existing files inside this project")
    receipt = {
        "receipt_id": str(uuid.uuid4()),
        "new_project": new_project,
        "turn": _turn(engine, project, client, session_id),
        "responsibilities": responsibilities,
        "shared_units": shared_units,
        "consumers": consumers,
        "differences": differences,
        "inspected_paths": inspected_paths,
    }
    key = "reuse-preflight:" + client + ":" + session_id
    with engine.connect(project) as db:
        db.execute(
            "INSERT INTO sync_state(source_id,cursor,status) VALUES(?,?,'recorded') "
            "ON CONFLICT(source_id) DO UPDATE SET cursor=excluded.cursor,status=excluded.status",
            (key, json.dumps(receipt)),
        )
    return receipt


def check_reuse_preflight(engine: Any, payload: dict[str, Any], client: str) -> dict[str, Any]:
    if not _may_write(payload):
        return {}
    session = str(payload.get("session_id") or payload.get("thread_id") or "")
    cwd = payload.get("cwd") or payload.get("working_directory")
    resolved = engine.resolve_project(
        client, session, payload.get("project_ref"), [cwd] if cwd else []
    )
    project = resolved.get("project_id")
    if project:
        key = "reuse-preflight:" + client + ":" + session
        with engine.connect(project) as db:
            row = db.execute("SELECT cursor FROM sync_state WHERE source_id=?", (key,)).fetchone()
        try:
            if row and json.loads(row[0]).get("turn") == _turn(engine, project, client, session):
                return {}
        except (ValueError, TypeError):
            pass
    args = {
        "client": client,
        "session_id": session,
        "responsibilities": "Describe the common responsibility or concrete not-applicable reason",
        "shared_units": ["implementation path or existing local unit"],
        "consumers": ["consumer path"],
        "differences": "Describe what varies or explain none",
        "inspected_paths": ["existing source file you inspected"],
    }
    command = "project-context reuse-preflight " + shlex.quote(str(project or "PROJECT_UUID"))
    command += " " + shlex.quote(json.dumps(args))
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "Modular pre-edit receipt missing for this project/session/turn. "
                "Inspect existing source with read-only tools, then run this CLI command with REAL map values "
                "(replace every descriptive placeholder). Text narration alone does not save a receipt. "
                + command
                + ". After a successful receipt, retry the write. "
                "For a truly empty new project, use inspected_paths=[] and new_project=true. "
                "Do not bypass the checkpoint. This applies to both clients; follow reusability.md."
            ),
        }
    }
