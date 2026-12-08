"""Evidence-backed knowledge lifecycle."""

import json
import uuid
from contextlib import nullcontext
from typing import Any

from .ingest import redact
from .models import json_text, require_text, utc_now
from .storage import increment_revision

STATUSES = {"proposed", "confirmed", "superseded", "disputed", "retracted"}


def record_decision(
    engine: Any,
    project_id: str,
    title: str,
    source_event_ids: list[str],
    status: str = "proposed",
    **kwargs: Any,
) -> dict[str, Any]:
    require_text(title, "title")
    if status not in STATUSES or not source_event_ids:
        raise ValueError("Decision requires valid status and project evidence")
    with nullcontext(kwargs.pop("_db")) if "_db" in kwargs else engine.connect(project_id) as db:
        rows = []
        for event_id in source_event_ids:
            row = db.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
            if row is None:
                raise ValueError("Evidence does not belong to project")
            rows.append(row)
        if status == "confirmed" and not any(
            r["role"] == "user" or r["source"] in ("document", "authoritative-document")
            for r in rows
        ):
            raise ValueError("Cannot confirm without user or authoritative document evidence")
        supersedes = kwargs.get("supersedes")
        if (
            supersedes
            and not db.execute("SELECT 1 FROM records WHERE record_id=?", (supersedes,)).fetchone()
        ):
            raise ValueError("Superseded record does not belong to project")
        contradicts = kwargs.get("contradicts")
        if (
            contradicts
            and not db.execute("SELECT 1 FROM records WHERE record_id=?", (contradicts,)).fetchone()
        ):
            raise ValueError("Contradicted record does not belong to project")
        record_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO records(record_id,kind,title,body,status,source_event_ids,created_at,metadata) VALUES(?,?,?,?,?,?,?,?)",
            (
                record_id,
                kwargs.get("kind", "decision"),
                redact(title),
                redact(kwargs.get("body", title)),
                status,
                json_text(source_event_ids),
                utc_now(),
                json_text(redact(kwargs.get("metadata", {}))),
            ),
        )
        if supersedes:
            db.execute(
                "UPDATE records SET status='superseded',superseded_by=? WHERE record_id=?",
                (record_id, supersedes),
            )
            db.execute(
                "INSERT INTO relations(relation_id,source_id,target_id,kind) VALUES(?,?,?,?)",
                (str(uuid.uuid4()), record_id, supersedes, "supersedes"),
            )
        if contradicts:
            db.execute(
                "UPDATE records SET status='disputed' WHERE record_id IN (?,?)",
                (record_id, contradicts),
            )
            db.execute(
                "INSERT INTO relations(relation_id,source_id,target_id,kind) VALUES(?,?,?,?)",
                (str(uuid.uuid4()), record_id, contradicts, "contradicts"),
            )
        increment_revision(db)
        row = dict(db.execute("SELECT * FROM records WHERE record_id=?", (record_id,)).fetchone())
    row["source_event_ids"] = json.loads(row["source_event_ids"])
    return row


def record_record(
    engine: Any,
    project_id: str,
    kind: str,
    title: str,
    source_event_ids: list[str],
    status: str = "proposed",
    **kwargs: Any,
) -> dict[str, Any]:
    if kind not in {"requirement", "decision", "finding", "task", "issue", "outcome", "summary"}:
        raise ValueError("Unsupported record kind")
    return record_decision(engine, project_id, title, source_event_ids, status, kind=kind, **kwargs)


def record_entity(
    engine: Any,
    project_id: str,
    kind: str,
    name: str,
    source: str,
    source_id: str,
    aliases: list[str] | None = None,
) -> dict[str, Any]:
    for value, label in (
        (kind, "kind"),
        (name, "name"),
        (source, "source"),
        (source_id, "source_id"),
    ):
        require_text(value, label)
    with engine.connect(project_id) as db:
        existing = db.execute(
            "SELECT entity_id FROM entities WHERE source=? AND source_id=?", (source, source_id)
        ).fetchone()
        entity_id = existing[0] if existing else str(uuid.uuid4())
        db.execute(
            "INSERT INTO entities(entity_id,kind,name,source,source_id,aliases) VALUES(?,?,?,?,?,?) ON CONFLICT(source,source_id) DO UPDATE SET name=excluded.name,aliases=excluded.aliases",
            (entity_id, kind, redact(name), source, source_id, json_text(redact(aliases or []))),
        )
        increment_revision(db)
        row = dict(db.execute("SELECT * FROM entities WHERE entity_id=?", (entity_id,)).fetchone())
    row["aliases"] = json.loads(row["aliases"])
    return row
