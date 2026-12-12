"""Current-turn reuse-map receipts for recognized file-writing tools.

Receipt presence is a workflow checkpoint, not proof of architectural correctness.
"""

import json
import re
import shlex
import uuid
from pathlib import Path
from typing import Any

from . import shell_words, storage, tool_guard

# Interpreter invocations that only run verification tools, not arbitrary code.
_VERIFY_MODULE = re.compile(r"\bpython\d*(?:\.\d+)?\s+-m\s+(?:pytest|unittest|mypy)\b")
_INTERPRETER = re.compile(r"\b(?:python\d*(?:\.\d+)?|node|perl|ruby)\b")


def _may_write(payload: dict[str, Any]) -> bool:
    name = tool_guard.tool_name(payload)
    if name in tool_guard.WRITE_TOOLS:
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


def _turn(engine: Any, project: str, client: str, session: str) -> list[str]:
    from .ingest import keyed  # retrievals hold identities keyed, as events do

    with engine.connect(project) as db:
        row = db.execute(
            "SELECT turn_id,prompt_revision FROM retrievals WHERE client=? AND session_id=? "
            "ORDER BY rowid DESC LIMIT 1",
            (keyed(client), keyed(session)),
        ).fetchone()
    if row is None:
        raise ValueError("No current prompt receipt; resolve the project's prompt hook first")
    return [row[0], row[1]]


# Claude Code subagent ids are opaque tokens; anything else is treated as "no subagent".
_AGENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def subagent_id(payload: dict[str, Any]) -> str | None:
    """Claude Code subagent id from a hook payload; None for a parent agent or Codex.

    Claude Code sends a subagent's tool calls with the parent's session_id plus
    agent_id/agent_type, while only the parent's prompts advance the session turn.
    Codex subagent hooks carry the parent session id and no agent id, so they keep the
    parent-turn binding.
    """
    value = payload.get("agent_id")
    return value if isinstance(value, str) and _AGENT_ID.fullmatch(value) else None


def _receipt_key(client: str, session: str, agent: str | None = None) -> str:
    from .ingest import keyed  # a secret-bearing session id never reaches sync_state

    key = "reuse-preflight:" + keyed(client) + ":" + keyed(session)
    return key + ":agent:" + agent if agent else key


def _load_receipt(engine: Any, project: str, key: str) -> dict[str, Any] | None:
    with engine.connect(project) as db:
        return storage.load_state(db, key, tolerant=True)


def _has_receipt(engine: Any, project: str, client: str, session: str, agent: str | None) -> bool:
    if agent:
        receipt = _load_receipt(engine, project, _receipt_key(client, session, agent))
        # A subagent's receipt lasts for that subagent: the parent's prompts and other
        # subagents' hand-backs advance the session turn while it is still working.
        if receipt is not None and receipt.get("agent_id") == agent:
            return True
    receipt = _load_receipt(engine, project, _receipt_key(client, session))
    if receipt is None:
        return False
    try:
        return bool(receipt.get("turn") == _turn(engine, project, client, session))
    except ValueError:
        return False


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
    agent_id: str | None = None,
) -> dict[str, Any]:
    if client not in {"claude-code", "codex"} or not session_id:
        raise ValueError("Valid native client and session required")
    if agent_id is not None and (
        not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id)
    ):
        raise ValueError("agent_id must be the subagent id named in the hook message")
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
        "agent_id": agent_id,
        "responsibilities": responsibilities,
        "shared_units": shared_units,
        "consumers": consumers,
        "differences": differences,
        "inspected_paths": inspected_paths,
    }
    key = _receipt_key(client, session_id, agent_id)
    with engine.connect(project) as db:
        storage.save_state(db, key, receipt, "recorded")
    return receipt


def _write_targets(payload: dict[str, Any], cwd: str | None) -> list[str]:
    """Absolute paths a write aims at: the tool's own targets or a shell command's redirects."""
    name = tool_guard.tool_name(payload)
    args = tool_guard.tool_input(payload)
    if name in tool_guard.WRITE_TOOLS:
        from .secret_guard import written  # the one owner of write-tool targets

        targets = written(name, args)[0]
    else:
        command = shell_words.unquoted(tool_guard.command_text(args))
        targets = shell_words.redirect_targets(command)
    paths = []
    for target in targets:
        if not target:
            continue
        path = Path(target).expanduser()
        if not path.is_absolute():
            if not cwd:
                continue
            path = Path(cwd) / path
        paths.append(str(path))
    return paths


def check_reuse_preflight(engine: Any, payload: dict[str, Any], client: str) -> dict[str, Any]:
    if not _may_write(payload):
        return {}
    session = tool_guard.session_id(payload)
    agent = subagent_id(payload)
    cwd = payload.get("cwd") or payload.get("working_directory")
    roots = ([cwd] if cwd else []) + _write_targets(payload, cwd)
    resolved = engine.resolve_project(client, session, payload.get("project_ref"), roots)
    project = resolved.get("project_id")
    if not project and not resolved.get("candidates"):
        # A projectless chat (a generated chat folder, any unregistered place) writing outside
        # every registered project: there is no project to reuse from. tool_guard still ran.
        return {}
    if not project:
        names = ", ".join(
            f"{c['project_id']} ({c['name']})" for c in resolved.get("candidates", [])
        )
        return tool_guard.deny(
            "This write touches more than one registered project: " + names + ". "
            "Work in one project at a time; record its reuse map with "
            "`project-context reuse-preflight <one of those IDs> ...`, then retry. "
            "Do not bypass the checkpoint; follow reusability.md."
        )
    if _has_receipt(engine, project, client, session, agent):
        return {}
    args: dict[str, Any] = {
        "client": client,
        "session_id": session,
        "responsibilities": "Describe the common responsibility or concrete not-applicable reason",
        "shared_units": ["implementation path or existing local unit"],
        "consumers": ["consumer path"],
        "differences": "Describe what varies or explain none",
        "inspected_paths": ["existing source file you inspected"],
    }
    if agent:
        args["agent_id"] = agent
    command = "project-context reuse-preflight " + shlex.quote(str(project))
    command += " " + shlex.quote(json.dumps(args))
    subagent_note = (
        "You are a subagent: keep agent_id in the map so the receipt lasts for your whole task. "
        if agent
        else ""
    )
    return tool_guard.deny(
        "Modular pre-edit receipt missing for this project/session/turn. "
        "Inspect existing source with read-only tools, then run this CLI command with REAL map values "
        "(replace every descriptive placeholder). Text narration alone does not save a receipt. "
        + command
        + ". After a successful receipt, retry the write. "
        + subagent_note
        + "For a truly empty new project, use inspected_paths=[] and new_project=true. "
        "Do not bypass the checkpoint. This applies to both clients; follow reusability.md."
    )
