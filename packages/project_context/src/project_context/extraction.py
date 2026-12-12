"""Durable, bounded extraction leases. No model or provider runs here."""

import hashlib
import json
import time
import uuid
from typing import Any

from .ingest import keyed, redact
from .knowledge import record_record
from .models import (
    PROMPT_SOURCE_PREFIX,
    is_continuation,
    is_injected_context,
    json_text,
    require_text,
)
from .storage import increment_revision

CHUNK_BYTES = 4096
BATCH_BYTES = 16384
BATCH_CHUNKS = 8
LEASE_SECONDS = 900
RECORD_KINDS = ["requirement", "decision", "finding", "task", "issue", "outcome", "summary"]


def _object(properties: dict, required: list[str]) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_EVIDENCE = {
    "type": "array",
    "minItems": 1,
    "items": _object(
        {"chunk_id": {"type": "string"}, "quote": {"type": "string", "minLength": 1}},
        ["chunk_id", "quote"],
    ),
}
SUBMISSION_SCHEMA = _object(
    {
        "records": {
            "type": "array",
            "items": _object(
                {
                    "id": {"type": "string"},
                    "kind": {"enum": RECORD_KINDS},
                    "title": {"type": "string"},
                    "body": {"type": "string"},
                    "status": {
                        "enum": ["proposed", "confirmed"],
                        "description": "Use proposed for paraphrases or interpretations. Confirmed requires body exactly equal to one evidence.quote from user or authoritative document; confirmed title is derived from that body.",
                    },
                    "evidence": _EVIDENCE,
                },
                ["kind", "title", "body", "status", "evidence"],
            ),
        },
        "entities": {
            "type": "array",
            "items": _object(
                {
                    "id": {"type": "string"},
                    "kind": {"type": "string"},
                    "name": {"type": "string"},
                    "evidence": _EVIDENCE,
                },
                ["id", "kind", "name", "evidence"],
            ),
        },
        "relations": {
            "type": "array",
            "items": _object(
                {
                    "source_id": {"type": "string"},
                    "target_id": {"type": "string"},
                    "kind": {
                        "type": "string",
                        "description": "Fact links (optional, at most 6): kind is depends_on, supports, contradicts, updates or related; each end is a record id from this submission or a link_candidates id.",
                    },
                    "evidence": _EVIDENCE,
                },
                ["source_id", "target_id", "kind", "evidence"],
            ),
        },
        "reviewed_chunk_ids": {"type": "array", "items": {"type": "string"}, "uniqueItems": True},
    },
    ["records", "entities", "relations", "reviewed_chunk_ids"],
)
SCHEMA_TEXT = json.dumps(SUBMISSION_SCHEMA, separators=(",", ":"))
# The schema is sent once per client session; the show-once table tracks it like a pointer,
# so startup/clear/compact resets resend it (retrieval.SHOWN_RESET_SOURCES).
SCHEMA_LOCATOR = "schema:extraction-v2"
SCHEMA_REF = SCHEMA_LOCATOR + " was sent earlier this session; full_schema=true resends it"
LINK_KINDS = ("depends_on", "supports", "contradicts", "updates", "related")
LINK_HINT = (
    "Optional relations: link a new record (its submission id) to a link_candidates id only when "
    "one truly depends_on, supports, contradicts or updates the other (else related); at most 6."
)
MAX_CANDIDATES = 6
MAX_LINKS = 6


def batch_terms(texts: list[str]) -> list[str]:
    from .retrieval import frequent_terms

    return frequent_terms(texts)


def _candidate(row: Any) -> dict:
    """One offered fact as the assistant sees it: id, kind and a 64-byte redacted title."""
    from .retrieval import TITLE_BYTES, clip

    return {
        "id": row["record_id"],
        "kind": row["kind"],
        "title": clip(row["title"] or "", TITLE_BYTES),
    }


def _link_candidates(db: Any, texts: list[str]) -> list[dict]:
    from .retrieval import ranked_records

    return [_candidate(r) for r in ranked_records(db, batch_terms(texts))[:MAX_CANDIDATES]]


def _capture_origin(row: Any, flags: dict) -> str | None:
    if row["source_id"].startswith(PROMPT_SOURCE_PREFIX):
        return "prompt_hook"
    return "transcript" if flags.get("capture_origin") == "transcript" else None


def _duplicate_user_capture(db: Any, row: Any, origin: str | None) -> bool:
    """A prompt is captured once by the hook and once from the transcript.

    Pair the two captures one-to-one: queue this copy only while its origin has not
    fallen behind the other origin for the same body, so genuine repeats survive.
    """
    if row["role"] != "user" or origin is None:
        return False
    counts = dict(
        db.execute(
            "SELECT CASE WHEN e.source_id LIKE ? THEN 'prompt_hook' ELSE 'transcript' END,"
            "COUNT(*) FROM events e JOIN extraction_events x USING(event_id) "
            "WHERE e.source=? AND e.session_id=? AND e.role='user' AND e.body=? AND ("
            "e.source_id LIKE ? OR json_extract(e.metadata,'$.metadata.capture_origin')="
            "'transcript') GROUP BY 1",
            (
                PROMPT_SOURCE_PREFIX + "%",
                row["source"],
                row["session_id"],
                row["body"],
                PROMPT_SOURCE_PREFIX + "%",
            ),
        ).fetchall()
    )
    other = "transcript" if origin == "prompt_hook" else "prompt_hook"
    return counts.get(origin, 0) < counts.get(other, 0)


def _sync(db: Any, client: str | None = None, session_id: str | None = None) -> None:
    # Process a bounded number of unseen sources per pass; indexed checkpoint avoids archive scans.
    rows = db.execute(
        "SELECT * FROM events WHERE event_id NOT IN (SELECT event_id FROM extraction_events) ORDER BY rowid LIMIT 100"
    ).fetchall()
    if client is not None:
        recent = db.execute(
            "SELECT * FROM events WHERE source=? AND session_id=? AND event_id NOT IN (SELECT event_id FROM extraction_events) ORDER BY rowid DESC LIMIT 50",
            (client, session_id),
        ).fetchall()
        rows = list({r["event_id"]: r for r in [*recent, *rows[:50]]}.values())
    for row in rows:
        metadata = json.loads(row["metadata"])
        nested = metadata.get("metadata", {})
        flags = {**metadata, **(nested if isinstance(nested, dict) else {})}
        excluded = (
            bool(row["quarantined"])
            or row["role"] not in ("user", "assistant", "document")
            # Stop reasons Codex replays as prompts (hook text, never user evidence).
            or is_continuation(row["body"])
            # Hook-injected pointer blocks and policy lines (current and older formats).
            or is_injected_context(row["body"])
            or any(
                flags.get(k)
                for k in ("context_packet", "retrieval_packet", "extraction_bookkeeping")
            )
            or any(
                str(flags.get(k, ""))
                .replace("_", "-")
                .replace(".", "-")
                .startswith(
                    (
                        "project-context",
                        "claim-extraction",
                        "complete-extraction",
                        "extraction-status",
                    )
                )
                for k in ("tool_name", "tool", "name")
            )
            or _duplicate_user_capture(db, row, _capture_origin(row, flags))
        )
        if not excluded:
            body = row["body"].encode()
            offset = 0
            while offset < len(body):
                piece = body[offset : offset + CHUNK_BYTES].decode("utf-8", errors="ignore")
                chunk_id = hashlib.sha256(
                    f"{row['event_id']}:{row['revision']}:{offset}".encode()
                ).hexdigest()
                db.execute(
                    "INSERT OR IGNORE INTO extraction_chunks(chunk_id,event_id,revision,body,source,role,offset_bytes,total_bytes) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        chunk_id,
                        row["event_id"],
                        row["revision"],
                        piece,
                        row["source"],
                        row["role"],
                        offset,
                        len(body),
                    ),
                )
                offset += len(piece.encode())
        db.execute("INSERT INTO extraction_events VALUES(?)", (row["event_id"],))
    cutoff = time.time()
    db.execute(
        "UPDATE extraction_chunks SET batch_id=NULL WHERE state='pending' AND batch_id IN (SELECT batch_id FROM extraction_batches WHERE status='leased' AND expires_at<=?)",
        (cutoff,),
    )
    db.execute(
        "UPDATE extraction_batches SET status='expired' WHERE status='leased' AND expires_at<=?",
        (cutoff,),
    )


def _counts(db: Any) -> dict:
    return {
        "pending_chunks": db.execute(
            "SELECT COUNT(*) FROM extraction_chunks WHERE state='pending'"
        ).fetchone()[0],
        "leased_chunks": db.execute(
            "SELECT COUNT(*) FROM extraction_chunks WHERE state='pending' AND batch_id IS NOT NULL"
        ).fetchone()[0],
        "completed_chunks": db.execute(
            "SELECT COUNT(*) FROM extraction_chunks WHERE state='completed'"
        ).fetchone()[0],
        "completed_batches": db.execute(
            "SELECT COUNT(*) FROM extraction_batches WHERE status='completed'"
        ).fetchone()[0],
        "errors": db.execute(
            "SELECT COUNT(*) FROM extraction_batches WHERE status='expired'"
        ).fetchone()[0],
        "unqueued_events": db.execute(
            "SELECT COUNT(*) FROM events WHERE event_id NOT IN (SELECT event_id FROM extraction_events)"
        ).fetchone()[0],
    }


def extraction_status(engine: Any, project_id: str) -> dict:
    with engine.connect(project_id) as db:
        db.execute("BEGIN IMMEDIATE")
        _sync(db)
        return _counts(db)


def claim_extraction(
    engine: Any, project_id: str, client: str, session_id: str, full_schema: bool = False
) -> dict:
    if client not in ("codex", "claude-code"):
        raise ValueError("Unsupported extraction client")
    require_text(client, "client")
    raw_session = require_text(session_id, "session_id")
    result = _claim(engine, project_id, client, keyed(raw_session))
    if result["chunks"]:
        from .retrieval import mark_shown, shown_locators

        if full_schema or SCHEMA_LOCATOR not in shown_locators(
            engine, project_id, client, raw_session
        ):
            result["submission_schema"] = SCHEMA_TEXT
            mark_shown(engine, project_id, client, raw_session, [SCHEMA_LOCATOR])
        else:
            result["schema_ref"] = SCHEMA_REF
    return result


def _stored_candidates(db: Any, batch_id: str) -> list[dict]:
    return [
        _candidate(r)
        for r in db.execute(
            "SELECT r.record_id,r.kind,r.title FROM batch_link_candidates c "
            "JOIN records r USING(record_id) WHERE c.batch_id=? ORDER BY c.rowid",
            (batch_id,),
        )
    ]


def _claim(engine: Any, project_id: str, client: str, session_id: str) -> dict:
    """One leased batch for the (keyed) session, with link candidates; schema handled by caller."""
    with engine.connect(project_id) as db:
        db.execute("BEGIN IMMEDIATE")
        _sync(db, client, session_id)
        existing = db.execute(
            "SELECT * FROM extraction_batches WHERE client=? AND session_id=? AND status='leased' ORDER BY rowid LIMIT 1",
            (client, session_id),
        ).fetchone()
        if existing:
            batch_id, lease_token = existing["batch_id"], existing["lease_token"]
            selected = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM extraction_chunks WHERE batch_id=? ORDER BY rowid", (batch_id,)
                )
            ]
        else:
            selected = []
            size = 0
            # Reserve half the pass for old backlog and half for this active session.
            oldest = db.execute(
                "SELECT * FROM extraction_chunks WHERE state='pending' AND batch_id IS NULL ORDER BY rowid LIMIT ?",
                (BATCH_CHUNKS // 2,),
            ).fetchall()
            recent = db.execute(
                "SELECT c.* FROM extraction_chunks c JOIN events e USING(event_id) WHERE c.state='pending' AND c.batch_id IS NULL AND e.session_id=? AND e.source=? ORDER BY e.rowid DESC,c.rowid ASC LIMIT ?",
                (session_id, client, BATCH_CHUNKS // 2),
            ).fetchall()
            interleaved = [r for pair in zip(oldest, recent) for r in pair]
            candidates = {r["chunk_id"]: r for r in [*interleaved, *oldest, *recent]}
            for row in candidates.values():
                if size + len(row["body"].encode()) > BATCH_BYTES:
                    break
                selected.append(dict(row))
                size += len(row["body"].encode())
            batch_id, lease_token = str(uuid.uuid4()), str(uuid.uuid4())
            if selected:
                db.execute(
                    "INSERT INTO extraction_batches(batch_id,client,session_id,lease_token,expires_at,status) VALUES(?,?,?,?,?,?)",
                    (
                        batch_id,
                        client,
                        session_id,
                        lease_token,
                        time.time() + LEASE_SECONDS,
                        "leased",
                    ),
                )
                db.executemany(
                    "UPDATE extraction_chunks SET batch_id=? WHERE chunk_id=?",
                    [(batch_id, r["chunk_id"]) for r in selected],
                )
                db.executemany(
                    "INSERT OR IGNORE INTO batch_link_candidates(batch_id,record_id) VALUES(?,?)",
                    [
                        (batch_id, c["id"])
                        for c in _link_candidates(db, [r["body"] for r in selected])
                    ],
                )
        # Candidates matter only while a batch is leased; drop the rest.
        db.execute(
            "DELETE FROM batch_link_candidates WHERE batch_id NOT IN "
            "(SELECT batch_id FROM extraction_batches WHERE status='leased')"
        )
        offered = _stored_candidates(db, batch_id) if selected else []
        return dict(
            batch_id=batch_id if selected else None,
            lease_token=lease_token if selected else None,
            chunks=[
                {
                    k: r[k]
                    for k in (
                        "chunk_id",
                        "event_id",
                        "revision",
                        "body",
                        "source",
                        "role",
                        "offset_bytes",
                        "total_bytes",
                    )
                }
                for r in sorted(selected, key=lambda row: (row["event_id"], row["offset_bytes"]))
            ],
            **({"link_candidates": offered, "link_hint": LINK_HINT} if offered else {}),
            **_counts(db),
        )


def complete_extraction(
    engine: Any,
    project_id: str,
    client: str,
    session_id: str,
    batch_id: str,
    lease_token: str,
    records: list[dict],
    entities: list[dict],
    relations: list[dict],
    reviewed_chunk_ids: list[str],
) -> dict:
    import jsonschema

    payload = {
        "records": records,
        "entities": entities,
        "relations": relations,
        "reviewed_chunk_ids": reviewed_chunk_ids,
    }
    try:
        jsonschema.validate(payload, SUBMISSION_SCHEMA)
    except jsonschema.ValidationError:
        # The schema is sent once per session, so the error carries it for a lost copy.
        raise ValueError("Invalid extraction submission schema: " + SCHEMA_TEXT) from None
    fingerprint = hashlib.sha256(json_text(payload).encode()).hexdigest()
    with engine.connect(project_id) as db:
        db.execute("BEGIN IMMEDIATE")
        batch = db.execute(
            "SELECT * FROM extraction_batches WHERE batch_id=?", (batch_id,)
        ).fetchone()
        if batch is None or (batch["client"], batch["session_id"], batch["lease_token"]) != (
            client,
            keyed(session_id) if isinstance(session_id, str) else session_id,
            lease_token,
        ):
            raise ValueError("Invalid extraction lease ownership")
        if batch["status"] == "completed":
            if batch["payload_hash"] != fingerprint:
                raise ValueError("Completed payload cannot change")
            return json.loads(batch["receipt"])
        if batch["status"] != "leased" or batch["expires_at"] <= time.time():
            raise ValueError("Extraction lease expired")
        chunks = {
            r["chunk_id"]: dict(r)
            for r in db.execute("SELECT * FROM extraction_chunks WHERE batch_id=?", (batch_id,))
        }
        if set(reviewed_chunk_ids) != set(chunks):
            raise ValueError("Exact chunk coverage required")

        def provenance(item: dict) -> dict:
            return {
                "batch_id": batch_id,
                "evidence": [
                    {
                        **r,
                        "event_id": chunks[r["chunk_id"]]["event_id"],
                        "revision": chunks[r["chunk_id"]]["revision"],
                    }
                    for r in item["evidence"]
                ],
            }

        def evidence(item: dict) -> list[str]:
            for ref in item["evidence"]:
                if (
                    ref["chunk_id"] not in chunks
                    or ref["quote"] not in chunks[ref["chunk_id"]]["body"]
                ):
                    raise ValueError("Evidence must quote a leased chunk verbatim")
            return list(dict.fromkeys(chunks[r["chunk_id"]]["event_id"] for r in item["evidence"]))

        ids: dict[str, str] = {}
        submitted: set[str] = set()  # record ids saved by this submission (fact-link ends)
        receipt: dict[str, Any] = {
            "batch_id": batch_id,
            "record_ids": [],
            "entity_ids": [],
            "relation_ids": [],
        }

        def register(item: dict, actual: str) -> None:
            if "id" in item:
                if item["id"] in ids:
                    raise ValueError("Duplicate submission id")
                ids[item["id"]] = actual

        for record in records:
            events = evidence(record)
            if record["status"] == "confirmed" and not any(
                record["body"] == r["quote"]
                and (
                    chunks[r["chunk_id"]]["role"] == "user"
                    or chunks[r["chunk_id"]]["source"] in ("document", "authoritative-document")
                )
                for r in record["evidence"]
            ):
                raise ValueError(
                    "Confirmed body must quote authoritative evidence; inference remains proposed"
                )
            result = record_record(
                engine,
                project_id,
                record["kind"],
                record["body"][:160] if record["status"] == "confirmed" else record["title"],
                events,
                record["status"],
                body=record["body"],
                metadata={"extraction": provenance(record)},
                _db=db,
            )
            register(record, result["record_id"])
            submitted.add(result["record_id"])
            if result["record_id"] not in receipt["record_ids"]:  # Merged submissions share one.
                receipt["record_ids"].append(result["record_id"])
        for entity in entities:
            evidence(entity)
            entity_id = str(uuid.uuid4())
            register(entity, entity_id)
            db.execute(
                "INSERT INTO entities(entity_id,kind,name,source,source_id,metadata) VALUES(?,?,?,?,?,?)",
                (
                    entity_id,
                    entity["kind"],
                    redact(entity["name"]),
                    "extraction",
                    f"{batch_id}:{entity['id']}",
                    json_text(redact({"extraction": provenance(entity)})),
                ),
            )
            receipt["entity_ids"].append(entity_id)
        offered = {
            r[0]
            for r in db.execute(
                "SELECT record_id FROM batch_link_candidates WHERE batch_id=?", (batch_id,)
            )
        }
        fact_links = 0

        def skip(relation: dict, reason: str) -> None:
            # A bad link never costs the facts: it is left out and reported in the receipt.
            receipt.setdefault("skipped_relations", []).append(
                {
                    "source_id": relation["source_id"],
                    "target_id": relation["target_id"],
                    "reason": reason,
                }
            )

        def is_record(identity: str) -> bool:
            return bool(
                db.execute("SELECT 1 FROM records WHERE record_id=?", (identity,)).fetchone()
            )

        def is_entity(identity: str) -> bool:
            return bool(
                db.execute("SELECT 1 FROM entities WHERE entity_id=?", (identity,)).fetchone()
            )

        for relation in relations:
            try:
                evidence(relation)
            except ValueError:
                skip(relation, "evidence")
                continue
            endpoints = [ids.get(relation[k], relation[k]) for k in ("source_id", "target_id")]
            if not all(
                db.execute(
                    "SELECT record_id FROM records WHERE record_id=? UNION SELECT entity_id FROM entities WHERE entity_id=?",
                    (endpoint, endpoint),
                ).fetchone()
                for endpoint in endpoints
            ):
                if any(is_entity(endpoint) for endpoint in endpoints):
                    # Entity relationships keep their original contract.
                    raise ValueError("Relationship endpoint does not belong to project")
                skip(relation, "end")
                continue
            merged = endpoints[0] == endpoints[1] and relation["source_id"] != relation["target_id"]
            if not merged and all(is_record(endpoint) for endpoint in endpoints):
                # A fact link: an agreed kind, ends from this batch or its offered candidates.
                if relation["kind"] not in LINK_KINDS:
                    skip(relation, "kind")
                    continue
                if relation["source_id"] == relation["target_id"]:
                    skip(relation, "self")
                    continue
                if not all(e in submitted or e in offered for e in endpoints):
                    skip(relation, "end")
                    continue
                if endpoints[0] != endpoints[1]:
                    if fact_links >= MAX_LINKS:
                        skip(relation, "cap")
                        continue
                    fact_links += 1
            if endpoints[0] == endpoints[1] and relation["source_id"] != relation["target_id"]:
                # Two submissions merged into one row: a self-loop would be noise, so report it.
                receipt.setdefault("merged_self_relation", []).append(
                    {
                        "source_id": relation["source_id"],
                        "target_id": relation["target_id"],
                        "record_id": endpoints[0],
                    }
                )
                continue
            relation_id = str(uuid.uuid4())
            db.execute(
                "INSERT INTO relations VALUES(?,?,?,?,?)",
                (
                    relation_id,
                    *endpoints,
                    redact(relation["kind"]),
                    json_text(redact({"extraction": provenance(relation)})),
                ),
            )
            receipt["relation_ids"].append(relation_id)
        db.execute("UPDATE extraction_chunks SET state='completed' WHERE batch_id=?", (batch_id,))
        db.execute(
            "UPDATE extraction_batches SET status='completed',payload_hash=?,receipt=? WHERE batch_id=?",
            (fingerprint, json_text(receipt), batch_id),
        )
        increment_revision(db)
        return receipt
