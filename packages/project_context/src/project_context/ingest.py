"""Normalize and redact evidence before durable storage."""

import hashlib
import json
import re
import uuid
from datetime import datetime
from typing import Any

from .models import json_text, require_text, utc_now
from .storage import increment_revision

SECRET_KEY = re.compile(
    r"(secret|password|passwd|token|api[_-]?key|authorization|credential)", re.IGNORECASE
)
SECRET_VALUE = re.compile(
    r"(?i)\b(api[_-]?key|password|passwd|token|secret)\s*[:=]\s*[^\s,;]+|\bBearer\s+[A-Za-z0-9._~+/-]+|\b(?:sk-|ghp_|github_pat_)[A-Za-z0-9_-]{12,}"
)


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if SECRET_KEY.search(str(k)) else redact(v) for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        value = re.sub(
            r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*?-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
            "[REDACTED]",
            value,
            flags=re.DOTALL,
        )
        value = re.sub(
            r"""(?i)(["']?(?:api[_-]?key|password|passwd|token|secret|authorization)["']?\s*[:=]\s*)["'][^"']*["']""",
            r"\1[REDACTED]",
            value,
        )
        return SECRET_VALUE.sub("[REDACTED]", value)
    return value


def record_event(engine: Any, project_id: str, event: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise TypeError("event must be an object")
    raw = dict(event)
    nested_metadata = raw.get("metadata", {})
    channels = [raw.get("role"), raw.get("channel"), raw.get("source_channel")]
    if isinstance(nested_metadata, dict):
        channels.extend([nested_metadata.get("channel"), nested_metadata.get("source_channel")])
    if any(
        str(channel).lower() in {"analysis", "reasoning", "thinking", "chain_of_thought"}
        for channel in channels
    ):
        raise ValueError("Hidden reasoning channels cannot be captured")
    body = require_text(raw.get("body", raw.get("content", raw.get("text"))), "body")
    source = require_text(raw.get("source", raw.get("client", "local")), "source")
    session = str(raw.get("session_id", "local"))
    source_id = raw.get("source_id", raw.get("message_id", raw.get("id")))
    if source_id is None:
        position = raw.get("source_position", raw.get("sequence"))
        if position is None:
            raise ValueError("source_id or source_position is required for replay safety")
        source_id = str(position)
    source_id = require_text(str(source_id), "source_id")
    safe = redact(raw)
    safe_body = redact(body)
    metadata = {k: v for k, v in safe.items() if k not in ("body", "content", "text")}
    event_time = safe.get("event_time", safe.get("timestamp"))
    fingerprint = hashlib.sha256(
        json_text(
            {
                "body": safe_body,
                "role": raw.get("role", "user"),
                "metadata": metadata,
                "source_status": safe.get("source_status", "current"),
                "branch": safe.get("branch"),
                "event_time": event_time,
            }
        ).encode()
    ).hexdigest()
    source_revision = safe.get("source_revision")
    with engine.connect(project_id) as db:
        db.execute("BEGIN IMMEDIATE")
        versions = db.execute(
            "SELECT event_id,revision,content_hash,metadata,event_time FROM events "
            "WHERE source=? AND session_id=? AND source_id=? ORDER BY revision DESC",
            (source, session, source_id),
        ).fetchall()
        for index, row in enumerate(versions):
            prior = json.loads(row["metadata"])
            same = prior.get("_event_fingerprint", row["content_hash"]) == fingerprint
            if source_revision is not None and prior.get("source_revision") == source_revision:
                if not same:
                    raise ValueError("Source revision reused with changed content")
                return {"event_id": row["event_id"], "revision": row["revision"], "inserted": False}
            if index == 0 and same:
                return {"event_id": row["event_id"], "revision": row["revision"], "inserted": False}
        if versions and event_time and versions[0]["event_time"]:
            try:
                older = datetime.fromisoformat(str(event_time)) < datetime.fromisoformat(
                    versions[0]["event_time"]
                )
            except (ValueError, TypeError):
                older = False
            if older:
                for row in versions:
                    if json.loads(row["metadata"]).get("_event_fingerprint") == fingerprint:
                        return {
                            "event_id": row["event_id"],
                            "revision": row["revision"],
                            "inserted": False,
                        }
                raise ValueError("Out-of-order revision requires explicit source_revision")
        revision = versions[0]["revision"] + 1 if versions else 1
        # Hash the canonical revision, so an edit reverting A -> B -> A is a distinct
        # revision while replaying the unchanged latest revision remains idempotent.
        digest = hashlib.sha256(json_text([fingerprint, revision]).encode()).hexdigest()
        event_id = str(uuid.uuid4())
        metadata["_event_fingerprint"] = fingerprint
        db.execute(
            "INSERT INTO events(event_id,source,source_id,session_id,role,body,content_hash,revision,event_time,captured_at,metadata,redacted,source_status,branch) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                event_id,
                source,
                source_id,
                session,
                raw.get("role", "user"),
                safe_body,
                digest,
                revision,
                event_time,
                utc_now(),
                json_text(metadata),
                int(safe != raw or safe_body != body),
                safe.get("source_status", "current"),
                safe.get("branch"),
            ),
        )
        db.execute("INSERT INTO events_fts(event_id,body) VALUES(?,?)", (event_id, safe_body))
        increment_revision(db)
    return {"event_id": event_id, "revision": revision, "inserted": True}
