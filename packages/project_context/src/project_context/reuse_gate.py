"""Current-turn reuse-map receipts for recognized file-writing tools.

Receipt presence is a workflow checkpoint, not proof of architectural correctness. The write
detection, project resolution, receipt keys and CLI command come from receipts.py, shared
with the design gate.
"""

import uuid
from typing import Any

from . import receipts, tool_guard
from .receipts import subagent_id

__all__ = ["check_reuse_preflight", "record_preflight", "subagent_id"]

_may_write = receipts.may_write
_PREFIX = "reuse-preflight"


def _turn(engine: Any, project: str, client: str, session: str) -> list[str]:
    from .ingest import keyed_pair  # retrievals hold identities keyed, as events do

    with engine.connect(project) as db:
        row = db.execute(
            "SELECT turn_id,prompt_revision FROM retrievals WHERE client=? AND session_id=? "
            "ORDER BY rowid DESC LIMIT 1",
            keyed_pair(client, session),
        ).fetchone()
    if row is None:
        raise ValueError("No current prompt receipt; resolve the project's prompt hook first")
    return [row[0], row[1]]


def _receipt_key(client: str, session: str, agent: str | None = None) -> str:
    return receipts.receipt_key(_PREFIX, client, session, agent)


def _load_receipt(engine: Any, project: str, key: str) -> dict[str, Any] | None:
    return receipts.load_receipt(engine, project, key)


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
    receipts.check_client(client, session_id)
    receipts.check_agent_id(agent_id)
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
    receipts.save_receipt(engine, project, _receipt_key(client, session_id, agent_id), receipt)
    return receipt


def check_reuse_preflight(engine: Any, payload: dict[str, Any], client: str) -> dict[str, Any]:
    if not _may_write(payload):
        return {}
    session = tool_guard.session_id(payload)
    agent = subagent_id(payload)
    project, denial = receipts.write_project(engine, payload, client, _PREFIX)
    if not project:
        # A projectless write passes ({}); one spanning several projects is denied.
        return denial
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
    command = receipts.cli_command(_PREFIX, project, args)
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
