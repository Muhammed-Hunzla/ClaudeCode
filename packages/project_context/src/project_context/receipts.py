"""The shared pipeline of the PreToolUse write gates (reuse_gate, design_gate).

One owner for: which tool calls may write, the paths a write aims at, the project a write
belongs to (projectless writes pass, writes spanning projects are denied), receipt keys per
project/client/session/subagent, and the exact CLI command a denial hands the assistant.
Shell commands are read by shell_writes (which may write; which files they write).
"""

import json
import re
import shlex
from pathlib import Path
from typing import Any

from . import shell_writes, storage, tool_guard

CLIENTS = frozenset({"claude-code", "codex"})


def may_write(payload: dict[str, Any]) -> bool:
    name = tool_guard.tool_name(payload)
    if name in tool_guard.WRITE_TOOLS:
        return True
    if name not in tool_guard.SHELL_TOOLS:
        return False
    # A receipt command needs no exemption: its JSON map is quoted data. Deliberately
    # conservative for code-capable shells; read-only tools and verification runs remain
    # available. This is not an exhaustive shell security parser.
    return shell_writes.writes(tool_guard.command_text(tool_guard.tool_input(payload)))


def cwd_of(payload: dict[str, Any]) -> str | None:
    value = payload.get("cwd") or payload.get("working_directory")
    return value if isinstance(value, str) and value else None


def absolute(targets: list[str], cwd: str | None) -> list[str]:
    """Targets as absolute paths; a relative one without a cwd is dropped."""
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


def write_targets(payload: dict[str, Any], cwd: str | None) -> list[str]:
    """Absolute paths a write aims at: the tool's own targets, or the files a shell command's
    known writers write (redirects, `sed -i`, `tee`, copy destinations ...; never a path the
    command only reads)."""
    name = tool_guard.tool_name(payload)
    args = tool_guard.tool_input(payload)
    if name in tool_guard.WRITE_TOOLS:
        from .secret_guard import written  # the one owner of write-tool targets

        targets = written(name, args)[0]
    else:
        targets = shell_writes.targets(tool_guard.command_text(args), cwd)
    return absolute(targets, cwd)


def write_project(
    engine: Any,
    payload: dict[str, Any],
    client: str,
    gate_command: str,
    extra_roots: list[str] | None = None,
) -> tuple[str | None, dict[str, Any]]:
    """(project id, denial) for a write: (None, {}) for a projectless write, (None, deny)
    naming `gate_command` when the write touches more than one registered project, and
    (id, {}) otherwise."""
    session = tool_guard.session_id(payload)
    cwd = cwd_of(payload)
    ref = payload.get("project_ref")
    roots = [cwd] if cwd else []
    if ref or not engine.session_projects(client, session):
        # An unbound chat is placed by its folder and what it writes together.
        roots += write_targets(payload, cwd) + (extra_roots or [])
    # Never binds, and a bound chat follows only its session folder: a write target or a path
    # in a command never moves a chat (ADR 0014).
    resolved = engine.resolve_project(client, session, ref, roots, bind=False)
    project = resolved.get("project_id")
    if project:
        return str(project), {}
    if not resolved.get("candidates"):
        # A projectless chat (a generated chat folder, any unregistered place) writing outside
        # every registered project: nothing to gate. tool_guard still ran.
        return None, {}
    names = ", ".join(f"{c['project_id']} ({c['name']})" for c in resolved.get("candidates", []))
    return None, tool_guard.deny(
        "This write touches more than one registered project: " + names + ". "
        "Work in one project at a time; record its receipt with "
        f"`project-context {gate_command} <one of those IDs> ...`, then retry. "
        "Do not bypass the checkpoint."
    )


# Claude Code subagent ids are opaque tokens; anything else is treated as "no subagent".
AGENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def subagent_id(payload: dict[str, Any]) -> str | None:
    """Claude Code subagent id from a hook payload; None for a parent agent or Codex.

    Claude Code sends a subagent's tool calls with the parent's session_id plus
    agent_id/agent_type, while only the parent's prompts advance the session turn.
    Codex subagent hooks carry the parent session id and no agent id, so they keep the
    parent-session binding.
    """
    value = payload.get("agent_id")
    return value if isinstance(value, str) and AGENT_ID.fullmatch(value) else None


def check_agent_id(agent_id: Any) -> None:
    if agent_id is not None and (not isinstance(agent_id, str) or not AGENT_ID.fullmatch(agent_id)):
        raise ValueError("agent_id must be the subagent id named in the hook message")


def check_client(client: Any, session_id: Any) -> None:
    if client not in CLIENTS or not isinstance(session_id, str) or not session_id:
        raise ValueError("Valid native client and session required")


def receipt_key(prefix: str, client: str, session: str, agent: str | None = None) -> str:
    from .ingest import session_key  # a secret-bearing session id never reaches sync_state

    key = session_key(prefix, client, session)
    return key + ":agent:" + agent if agent else key


def load_receipt(engine: Any, project: str, key: str) -> dict[str, Any] | None:
    with engine.connect(project) as db:
        return storage.load_state(db, key, tolerant=True)


def save_receipt(engine: Any, project: str, key: str, receipt: dict[str, Any]) -> None:
    with engine.connect(project) as db:
        storage.save_state(db, key, receipt, "recorded")


def cli_command(name: str, project: str, args: dict[str, Any]) -> str:
    """The exact `project-context <name> <project> '<json>'` command a denial prints."""
    return f"project-context {name} {shlex.quote(project)} {shlex.quote(json.dumps(args))}"
