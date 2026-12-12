"""Normalize and redact evidence before durable storage."""

import hashlib
import json
import uuid
from datetime import datetime
from typing import Any

from . import tool_guard
from .models import json_text, require_text, utc_now
from .secret_guard import REDACTION_MARK as _REDACTION_MARK
from .secret_guard import SECRET_KEY, apply_redactions, written
from .secret_guard import redaction_spans as strict_spans
from .secret_guard import scan as secret_scan
from .storage import increment_revision

PROMPT_CAP = 8000
MAX_CAPTURED_PATHS = 50


def redact_secrets(text: str) -> str:
    """Strict redaction of one string, driven by the same spans the leftover check uses."""
    return apply_redactions(text, strict_spans(text))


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


def marker_safe_cut(text: str, cut: int) -> int:
    """`cut`, backed up to the start of a redaction marker it would land inside (a cut marker
    would no longer read as redacted)."""
    for mark in _REDACTION_MARK.finditer(text):
        if mark.start() < cut < mark.end():
            cut = mark.start()
    return cut


def clip_text(text: str, limit: int) -> str:
    """At most `limit` characters; a longer text ends in `…`. Never cuts inside a redaction marker."""
    if len(text) <= limit:
        return text
    return text[: marker_safe_cut(text, max(limit - 1, 0))] + "…"


def cap_prompt(text: str, limit: int = PROMPT_CAP) -> str:
    """Keep the head (3/4) and tail (1/4) of an over-long prompt with a marker between.

    A cut never lands inside a redaction marker: a split marker would no longer read as
    redacted and could look like an assigned secret value to the quarantine scan.
    """
    if len(text) <= limit:
        return text
    head = (limit * 3) // 4
    tail = len(text) - (limit - head)
    for mark in _REDACTION_MARK.finditer(text):
        if mark.start() < head < mark.end():
            head = mark.end()
        if mark.start() < tail < mark.end():
            tail = mark.start()
    tail = max(tail, head)
    marker = f"\n[... {tail - head} characters omitted by project-context ...]\n"
    capped = text[:head] + marker + text[tail:]
    # Never longer than the input: a prompt just over the cap is kept whole.
    return capped if len(capped) < len(text) else text


def stored_body(body: str, role: str) -> str:
    """The exact body record_event stores: redacted first, then user prompts capped."""
    safe = str(redact(body))
    return cap_prompt(safe) if role.lower() == "user" else safe


# A block-finding value at least this long that appears verbatim in the stored text is a
# true repeat (``password=X ... the old X``), not a coincidence.
REPEAT_MIN = 12


def secret_leftovers(original: str, stored: str) -> list[str]:
    """Block-mode rule names a redaction failed to remove; never values.

    Two exact checks on each block-mode finding in the pre-redaction text:
    1. coverage: its span lies inside one strict-redaction span of that same text;
    2. no copy: its value (REPEAT_MIN characters or more) is not in the stored text.
    A value made only of redaction markers is our own text already present in the
    source (say, a pasted context packet), so it is exempt from the copy check.
    """
    spans = strict_spans(original)
    rules = set()
    for finding in secret_scan(original):
        covered = any(s.start <= finding.start and finding.end <= s.end for s in spans)
        value = original[finding.start : finding.end]
        copied = (
            len(value) >= REPEAT_MIN
            and bool(_REDACTION_MARK.sub("", value).strip())
            and value in stored
        )
        if not covered or copied:
            rules.add(finding.rule)
    return sorted(rules)


def keyed(value: str) -> str:
    """A stable stand-in for an identity value that contains a secret; others unchanged."""
    if not strict_spans(value) and not secret_scan(value):
        return value
    return "redacted:" + hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


def quarantine_count(engine: Any, project_id: str) -> int:
    with engine.connect(project_id) as db:
        return int(db.execute("SELECT COUNT(*) FROM events WHERE quarantined=1").fetchone()[0])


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
    # Identity columns are stored as written, so a secret in one becomes a stable keyed
    # form: replay lookup and dedupe stay deterministic and the value is never stored.
    source = keyed(require_text(raw.get("source", raw.get("client", "local")), "source"))
    session = keyed(str(raw.get("session_id", "local")))
    source_id = raw.get("source_id", raw.get("message_id", raw.get("id")))
    if source_id is None:
        position = raw.get("source_position", raw.get("sequence"))
        if position is None:
            raise ValueError("source_id or source_position is required for replay safety")
        source_id = str(position)
    source_id = keyed(require_text(str(source_id), "source_id"))
    role = keyed(require_text(raw.get("role", "user"), "role"))
    safe = redact(raw)
    safe_body = stored_body(body, role)
    metadata = {k: v for k, v in safe.items() if k not in ("body", "content", "text")}
    raw_metadata = {k: v for k, v in raw.items() if k not in ("body", "content", "text")}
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
    if source_revision is not None and secret_leftovers(
        str(raw.get("source_revision")), json_text(source_revision)
    ):
        source_revision = keyed(str(raw.get("source_revision")))
    # Quarantine: a value a block-mode rule found in the original text survives redaction.
    # Store only the rule names (and the replay key); the event is never indexed, chunked,
    # searched or fetched. The fingerprint above is computed first, so a replay of the
    # same capture stays idempotent.
    leftovers = sorted(
        {
            *secret_leftovers(body, safe_body),
            *secret_leftovers(json_text(raw_metadata), json_text(metadata)),
        }
    )
    if leftovers:
        safe_body = "[QUARANTINED: " + ", ".join(leftovers) + "]"
        metadata = {"quarantined_rules": leftovers}
        if source_revision is not None:
            metadata["source_revision"] = source_revision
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
            "INSERT INTO events(event_id,source,source_id,session_id,role,body,content_hash,"
            "revision,event_time,captured_at,metadata,redacted,source_status,branch,quarantined) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                event_id,
                source,
                source_id,
                session,
                role,
                safe_body,
                digest,
                revision,
                event_time,
                utc_now(),
                json_text(metadata),
                int(safe != raw or safe_body != body),
                safe.get("source_status", "current"),
                safe.get("branch"),
                int(bool(leftovers)),
            ),
        )
        if not leftovers:
            db.execute("INSERT INTO events_fts(event_id,body) VALUES(?,?)", (event_id, safe_body))
        increment_revision(db)
    return {"event_id": event_id, "revision": revision, "inserted": True}


def tool_capture_body(payload: dict[str, Any]) -> Any:
    """PostToolUse evidence: changed files are logged as paths only, never their content."""
    name = tool_guard.tool_name(payload)
    if name not in tool_guard.WRITE_TOOLS:
        return payload.get("tool_response")
    paths, _ = written(name, tool_guard.tool_input(payload))
    shown = sorted({path for path in paths if path})
    if not shown:
        return "Changed files (paths only): unknown"
    listed = ", ".join(shown[:MAX_CAPTURED_PATHS])
    extra = len(shown) - MAX_CAPTURED_PATHS
    return f"Changed files (paths only): {listed}" + (f", and {extra} more" if extra > 0 else "")
