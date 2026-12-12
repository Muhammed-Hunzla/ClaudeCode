"""Explicit selected-file imports; raw reasoning and tool payloads never enter storage."""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from . import storage


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") in ("text", "input_text", "output_text")
            and isinstance(block.get("text"), str)
        )
    return ""


# Claude Code rows the user did not type: injected skill/command text, compaction
# summaries and subagent (sidechain) conversations.
_NOT_USER_AUTHORED = ("isMeta", "isCompactSummary", "isSidechain")
# Codex injects host context as role=user messages, recognisable only by their opening
# heading or tag. File-attachment wrappers and question-card replies are user-authored
# and deliberately absent from this list.
_HOST_INJECTED_PREFIXES = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<hook_prompt",
    "<external_codex_apps_open_page>",
)


def _visible_message(*containers: Any) -> bool:
    hidden = {"analysis", "reasoning", "thinking", "chain_of_thought"}
    for container in containers:
        if not isinstance(container, dict):
            continue
        if any(container.get(flag) is True for flag in _NOT_USER_AUTHORED):
            return False
        if container.get("role") == "user" and (
            _text(container.get("content")).lstrip().startswith(_HOST_INJECTED_PREFIXES)
        ):
            return False
        if any(str(container.get(key, "")).lower() in hidden for key in ("role", "type")):
            return False
        for key in ("channel", "phase", "source_channel"):
            channel = container.get(key)
            if channel is not None and str(channel).lower() not in ("final", "commentary"):
                return False
        metadata = container.get("metadata")
        if isinstance(metadata, dict) and not _visible_message(metadata):
            return False
    return True


def _rows(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        value = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(value, dict):
        value = value.get("messages", [value])
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError("Selected export must contain message objects")
    return value


def import_transcript(engine: Any, project_id: str, path: Path, client: str) -> dict[str, Any]:
    """Reconcile appended public JSONL messages using a persisted byte cursor.

    Codex response/event mirrors share a content-occurrence identity. Separate
    per-family counts prevent duplicate mirrors even when appended on a later hook.
    Cursors advance only after complete JSON values, so a partial tail is retried.
    """
    if client not in ("claude-code", "codex"):
        raise ValueError("Unsupported transcript client")
    engine.project_root(project_id)
    path = Path(path).resolve(strict=True)
    stat = path.stat()
    key = "transcript:" + hashlib.sha256((client + str(path)).encode()).hexdigest()
    with engine.connect(project_id) as db:
        state = storage.load_state(db, key) or {}
    if (
        state.get("inode") != stat.st_ino
        or state.get("device") != stat.st_dev
        or state.get("offset", 0) > stat.st_size
        or (state.get("offset") == stat.st_size and state.get("mtime") != stat.st_mtime_ns)
    ):
        state = {}
    if state.get("offset") == stat.st_size and state.get("mtime") == stat.st_mtime_ns:
        return {"inserted": 0, "messages": 0, "client": client, "unchanged": True}
    offset = state.get("offset", 0)
    initial_offset = offset
    counts = state.get("counts", {})
    session = state.get("session", path.stem)
    branch = state.get("branch")
    worktree = state.get("worktree")
    line_number = state.get("line_number", 0)
    inserted = messages = assistant_messages = 0
    partial = False
    with path.open("rb") as handle:
        handle.seek(offset)
        while True:
            start = handle.tell()
            line = handle.readline(16 * 1024 * 1024 + 1)
            if not line:
                break
            if len(line) > 16 * 1024 * 1024:
                raise ValueError("Transcript line exceeds supported 16 MiB limit")
            if not line.strip():
                offset = handle.tell()
                line_number += 1
                continue
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, UnicodeError):
                if not line.endswith(b"\n"):
                    partial = True
                    offset = start
                    break
                raise ValueError("Malformed transcript JSONL record") from None
            if not isinstance(row, dict):
                raise TypeError("Unsupported transcript record shape")
            family = "claude"
            role = None
            body = ""
            if client == "codex":
                message = row.get("payload", {})
                if not isinstance(message, dict):
                    message = {}
                if row.get("type") == "session_meta":
                    session = str(message.get("id", session))
                    git = message.get("git", {})
                    branch = git.get("branch") if isinstance(git, dict) else None
                    worktree = message.get("cwd")
                elif row.get("type") == "response_item" and message.get("type") == "message":
                    role, body = message.get("role"), _text(message.get("content"))
                    family = "response"
                elif row.get("type") == "event_msg" and message.get("type") in (
                    "user_message",
                    "agent_message",
                ):
                    role = "user" if message["type"] == "user_message" else "assistant"
                    body = _text(message.get("message"))
                    family = "event"
                local_session = session
            else:
                message = row.get("message", {})
                if row.get("type") in ("user", "assistant") and isinstance(message, dict):
                    role = message.get("role", row["type"])
                    body = _text(message.get("content"))
                local_session = str(row.get("sessionId", session))
                branch = row.get("gitBranch")
                worktree = row.get("cwd")
            if not _visible_message(row, message):
                role = None
                body = ""
            if role in ("user", "assistant") and body.strip():
                identity = row.get("uuid", row.get("id", f"line:{line_number}"))
                if client == "codex":
                    fingerprint = hashlib.sha256((role + "\n" + body).encode()).hexdigest()
                    counter = family + ":" + fingerprint
                    counts[counter] = counts.get(counter, 0) + 1
                    identity = f"message:{fingerprint}:{counts[counter]}"
                result = engine.record_event(
                    project_id,
                    {
                        "source": client,
                        "session_id": local_session,
                        "source_id": str(identity),
                        "role": role,
                        "body": body,
                        "branch": branch,
                        "timestamp": row.get("timestamp") if client == "claude-code" else None,
                        "source_revision": str(identity)
                        if client == "codex"
                        else hashlib.sha256(
                            json.dumps(
                                [identity, row.get("timestamp"), line_number, body], sort_keys=True
                            ).encode()
                        ).hexdigest(),
                        "metadata": {"capture_origin": "transcript", "worktree": worktree},
                    },
                )
                inserted += int(result["inserted"])
                messages += 1
                assistant_messages += int(role == "assistant")
            offset = handle.tell()
            line_number += 1
    state = {
        "inode": stat.st_ino,
        "device": stat.st_dev,
        "mtime": stat.st_mtime_ns,
        "offset": offset,
        "counts": counts,
        "session": session,
        "branch": branch,
        "worktree": worktree,
        "line_number": line_number,
    }
    with engine.connect(project_id) as db:
        storage.save_state(db, key, state, "partial" if partial else "current")
    return {
        "inserted": inserted,
        "messages": messages,
        "client": client,
        "partial": partial,
        "assistant_messages": assistant_messages,
        "bytes_read": offset - initial_offset,
    }


def import_export(engine: Any, project_id: str, path: Path, source: str) -> dict[str, Any]:
    """Import only a caller-selected JSON/JSONL message export; never contact a service."""
    engine.project_root(project_id)
    if not isinstance(source, str) or not source.strip():
        raise ValueError("A selected source scope is required")
    rows = _rows(Path(path))
    inserted = 0
    occurrences: Counter[str] = Counter()
    omitted = 0
    for row in rows:
        if not _visible_message(row):
            omitted += 1
            continue
        body = _text(row.get("text", row.get("body", row.get("content"))))
        if not body.strip():
            continue
        fingerprint = hashlib.sha256(body.encode()).hexdigest()
        occurrences[fingerprint] += 1
        identity = row.get("id", row.get("source_id"))
        if identity is None:
            identity = f"{fingerprint}:{occurrences[fingerprint]}"
        status = row.get("source_status", row.get("status", "current"))
        upstream_revision = row.get("revision", row.get("updated_at"))
        revision = (
            str(upstream_revision)
            if upstream_revision is not None
            else hashlib.sha256(
                json.dumps([body, status, row.get("timestamp")], sort_keys=True).encode()
            ).hexdigest()
        )
        result = engine.record_event(
            project_id,
            {
                "source": source,
                "source_id": str(identity),
                "session_id": str(row.get("session_id", row.get("channel_id", "export"))),
                "role": row.get("role", "user"),
                "body": body,
                "source_revision": revision,
                "branch": row.get("branch"),
                "source_status": status,
                "metadata": {
                    "source_status": status,
                    "channel": row.get("channel"),
                    "source_channel": row.get("source_channel"),
                },
                "timestamp": row.get("timestamp"),
            },
        )
        inserted += int(result["inserted"])
    return {"inserted": inserted, "source": source, "omitted": omitted}


def _history_metadata(path: Path, client: str) -> tuple[str | None, str | None]:
    """Inspect at most 128 KiB / 100 lines; never return message content."""
    with path.open("r", encoding="utf-8") as handle:
        remaining = 131072
        for _ in range(100):
            line = handle.readline(min(remaining, 65536))
            remaining -= len(line.encode("utf-8"))
            if not line or remaining <= 0:
                break
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, UnicodeError):
                continue
            if not isinstance(row, dict):
                continue
            if client == "codex":
                if row.get("type") != "session_meta":
                    continue
                payload = row.get("payload", {})
                if isinstance(payload, dict):
                    cwd = payload.get("cwd")
                    return cwd if isinstance(cwd, str) else None, payload.get("id")
            elif isinstance(row.get("cwd"), str):
                return row["cwd"], row.get("sessionId")
    return None, None


def discover_history(engine: Any, project_id: str) -> list[dict[str, Any]]:
    """Return matching local-history paths only; this function imports nothing.

    Search current sessions only. Codex requires explicit session_meta.cwd.
    Claude can use its exact encoded project directory when cwd is unavailable.
    Unidentified/unsupported sessions are omitted, not asserted fully covered.
    """
    root = engine.project_root(project_id).resolve()
    # Claude Code names project folders by replacing non-alphanumeric characters with "-"
    # (observed for "/" and "."); the "/"-only spelling is kept for older folders.
    encoded_names = {re.sub(r"[^A-Za-z0-9-]", "-", str(root)), str(root).replace("/", "-")}
    from .spaces import client_config_dir

    sources = [
        ("claude-code", client_config_dir("claude-code") / "projects"),
        ("codex", client_config_dir("codex") / "sessions"),
    ]
    manifest: list[dict[str, Any]] = []
    for client, directory in sources:
        if not directory.is_dir() or directory.is_symlink():
            continue
        for path in sorted(directory.rglob("*.jsonl")):
            if not path.is_file() or path.is_symlink():
                continue
            # Do not cross symlinked directories even if traversal semantics change.
            if any(parent.is_symlink() for parent in path.parents if parent != directory):
                continue
            try:
                cwd, session = _history_metadata(path, client)
                matches = False
                if cwd is not None:
                    matches = _cwd_matches(engine, project_id, cwd)
                elif client == "claude-code":
                    matches = path.parent.parent == directory and path.parent.name in encoded_names
                if matches:
                    manifest.append(
                        {
                            "path": str(path),
                            "client": client,
                            "session_id": session or path.stem,
                            "matched_by": "cwd" if cwd else "claude-project-directory",
                        }
                    )
            except (OSError, UnicodeError):
                continue
    return manifest


def import_history(engine: Any, project_id: str) -> dict[str, Any]:
    """Reconcile only history identified with this enrolled project, reporting limits."""
    manifest = discover_history(engine, project_id)
    inserted = 0
    imported = 0
    errors = []
    for entry in manifest:
        try:
            result = import_transcript(engine, project_id, Path(entry["path"]), entry["client"])
            inserted += result["inserted"]
            imported += 1
        except (ValueError, TypeError, OSError) as error:
            errors.append({"path": entry["path"], "error": type(error).__name__})
    return {
        "inserted": inserted,
        "discovered": len(manifest),
        "imported": imported,
        "failed": len(errors),
        "errors": errors,
        "coverage": "matching-local-sessions-only",
        "limitations": [
            "metadata scan bounded to 128 KiB and 100 lines per file",
            "unidentified, archived and remote sessions excluded",
        ],
    }


def _cwd_matches(engine: Any, project_id: str, cwd: str) -> bool:
    candidate = Path(cwd)
    if not candidate.is_absolute():
        return False
    candidate = candidate.resolve()
    # Prefer the deepest enrolled root; parent projects must not absorb nested projects.
    matches = [
        project
        for project in engine.projects()
        if candidate.is_relative_to(Path(project["root"]).resolve())
    ]
    if not matches:
        return False
    owner = max(matches, key=lambda project: len(Path(project["root"]).parts))
    return owner["project_id"] == project_id


def transcript_matches_project(
    engine: Any,
    project_id: str,
    path: Path,
    client: str,
    workspace: str | None = None,
    *,
    session_id: str | None = None,
) -> bool:
    """Validate native supplied transcript against metadata, or its trusted hook cwd."""
    path = Path(path)
    if not path.is_file() or path.is_symlink():
        return False
    cwd, transcript_session = _history_metadata(path, client)
    if cwd is not None:
        if _cwd_matches(engine, project_id, cwd):
            return True
        # A native projectless chat may deliberately work in an enrolled repository.
        # Only its exact bound session can override an unowned workspace path.
        candidate = Path(cwd)
        if (
            not candidate.is_absolute()
            or not workspace
            or candidate.resolve() != Path(workspace).resolve()
        ):
            return False
        if any(
            candidate.resolve().is_relative_to(Path(p["root"]).resolve()) for p in engine.projects()
        ):
            return False
        if not session_id or transcript_session != session_id:
            return False
        binding = engine.resolve_project(client, session_id)
        return binding.get("status") == "resolved" and binding.get("project_id") == project_id
    return bool(workspace and _cwd_matches(engine, project_id, workspace))
