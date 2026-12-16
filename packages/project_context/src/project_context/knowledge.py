"""Evidence-backed knowledge lifecycle."""

import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import dedupe
from .ingest import redact
from .models import LEVEL_RANK, better_level, json_text, require_text, utc_now
from .storage import (
    connect_read_only,
    evidence_list,
    increment_revision,
    purge_derived_search,
)

STATUSES = {"proposed", "observed", "confirmed", "superseded", "disputed", "retracted"}
# Current facts: not closed by a newer fact and not superseded or retracted.
STATUS_CURRENT = "status NOT IN ('superseded','retracted')"
CURRENT = "valid_to IS NULL AND " + STATUS_CURRENT
# Only rows at a level take part in merging, in either direction: a disputed, superseded or
# retracted row is never merged into, merged away or reopened.
_LEVELS = ",".join(f"'{level}'" for level in LEVEL_RANK)
_CLOSED = ("superseded", "retracted")
FUZZY_SCAN_LIMIT = 500
# Rows written without a content key (v3-era writers after the v4 migration) are matched on
# their normalised text, scanning at most this many of the newest such rows per write.
UNKEYED_SCAN_LIMIT = 500
PROVENANCE_LIMIT = 50
# Only record_observation holds this object; JSON from the CLI or MCP cannot produce it.
_HOOK_ORIGIN = object()
# Only condense holds this one: it alone may write the reserved condensed:<topic> subjects.
_CONDENSE_ORIGIN = object()
CONDENSED_PREFIX = "condensed:"
# A topic is condensed once its current records exceed this many body lines.
CONDENSE_LINES = 200
CONDENSE_SHOWN = 120
# SQL: the row is a condensed summary (derived data, never a member, deleted when replaced).
CONDENSED_SUBJECT = (
    f"substr(COALESCE(subject_key,''),1,{len(CONDENSED_PREFIX)})='{CONDENSED_PREFIX}'"
)
# Counts writes to records (record_decision is their single write path). The project revision
# is no use for skipping condense: every Stop records an event, which bumps it.
RECORDS_REVISION_KEY = "records_revision"
# The records revision the last full condense scan saw.
CONDENSE_MARK_KEY = "condense_records_revision"
USER_HELD_REASON = "reserved subject held by a user record"


def _bump_records_revision(db: sqlite3.Connection) -> None:
    db.execute(
        "INSERT INTO metadata(key,value) VALUES(?,'1') "
        "ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1",
        (RECORDS_REVISION_KEY,),
    )


def _metadata_value(db: sqlite3.Connection, key: str) -> str | None:
    row = db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
    return None if row is None else str(row[0])


MAX_SUBJECT_KEY_LENGTH = 200
RECORD_KINDS = frozenset(
    {"requirement", "decision", "finding", "task", "issue", "outcome", "summary"}
)


def _at(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _timestamp(value: Any) -> str:
    if value is None:
        return utc_now()
    try:
        return _at(str(value)).astimezone(UTC).isoformat()
    except (ValueError, OverflowError):
        raise ValueError("valid_from must be an ISO-8601 time") from None


def _empty(value: Any) -> bool:
    return value is None or value in ("", [], {}) or (isinstance(value, str) and not value.strip())


def _mergeable(row: sqlite3.Row) -> bool:
    return row["status"] in LEVEL_RANK and evidence_list(row["source_event_ids"]) is not None


def _release_key(db: sqlite3.Connection, row: sqlite3.Row) -> None:
    """Free a current key held by a row that must never merge, without deleting anything.

    Superseded or retracted rows are closed, as the v4 migration closes them; disputed rows
    and rows with malformed evidence lose only their key, as the migration leaves them.
    """
    if row["status"] in _CLOSED:
        db.execute(
            "UPDATE records SET valid_to=COALESCE(valid_from,created_at,?) WHERE record_id=?",
            (utc_now(), row["record_id"]),
        )
    else:
        db.execute("UPDATE records SET content_key=NULL WHERE record_id=?", (row["record_id"],))


def _find_unkeyed(
    db: sqlite3.Connection, kind: str, key: str, subject_key: str | None
) -> sqlite3.Row | None:
    """Match a current row written without a key and key it lazily, inside this transaction.

    No current row holds ``key`` (checked first), so giving the match that key cannot collide.
    """
    for row in db.execute(
        "SELECT * FROM records WHERE kind=? AND content_key IS NULL AND valid_to IS NULL "
        f"AND subject_key IS ? AND status IN ({_LEVELS}) ORDER BY rowid DESC LIMIT ?",
        (kind, subject_key, UNKEYED_SCAN_LIMIT),
    ):
        if (
            isinstance(row["body"], str)
            and dedupe.normalise(row["body"])
            and dedupe.content_key(kind, row["body"], subject_key) == key
            and _mergeable(row)
        ):
            db.execute(
                "UPDATE records SET content_key=?,valid_from=COALESCE(valid_from,created_at,?) "
                "WHERE record_id=?",
                (key, utc_now(), row["record_id"]),
            )
            found: sqlite3.Row = db.execute(
                "SELECT * FROM records WHERE record_id=?", (row["record_id"],)
            ).fetchone()
            return found
    return None


def _current_holder(db: sqlite3.Connection, key: str | None) -> sqlite3.Row | None:
    """The current row holding ``key``; a holder that must never merge gives the key up."""
    if key is None:
        return None
    row: sqlite3.Row | None = db.execute(
        "SELECT * FROM records WHERE content_key=? AND valid_to IS NULL", (key,)
    ).fetchone()
    if row is not None and not _mergeable(row):
        _release_key(db, row)
        return None
    return row


def _fuzzy_compatible(body: str, status: str, candidate: sqlite3.Row) -> bool:
    """Whether a near-identical (non-exact) candidate may absorb this fact.

    A fuzzy merge must never join facts that could mean different things: confirmed facts
    dedupe only by exact key, a fact never fuzzy-joins a lower level, and texts that differ
    in negation or in their numbers stay apart however similar they look.
    """
    other = candidate["body"]
    return (
        isinstance(other, str)
        and "confirmed" not in (status, candidate["status"])
        and LEVEL_RANK[status] >= LEVEL_RANK[candidate["status"]]
        and dedupe.same_polarity(body, other)
        and dedupe.same_numbers(body, other)
        and _mergeable(candidate)
    )


def _find_duplicate(
    db: sqlite3.Connection,
    kind: str,
    key: str | None,
    body: str,
    subject_key: str | None,
    status: str,
) -> sqlite3.Row | None:
    if key is None:
        return None
    row = _current_holder(db, key) or _find_unkeyed(db, kind, key, subject_key)
    if row is not None or subject_key is not None or not dedupe.fuzzy_eligible(body):
        return row
    if status == "confirmed":
        return None
    # Subject-keyed facts never fuzzy-merge: a near-identical newer value must win instead.
    best, best_score = None, dedupe.FUZZY_THRESHOLD
    for candidate in db.execute(
        f"SELECT * FROM records WHERE kind=? AND subject_key IS NULL AND {CURRENT} "
        f"AND status IN ({_LEVELS}) ORDER BY rowid DESC LIMIT ?",
        (kind, FUZZY_SCAN_LIMIT),
    ):
        if not isinstance(candidate["body"], str):
            continue
        score = dedupe.similarity(body, candidate["body"])
        # Highest similarity wins; on a tie the newest candidate (scanned first) is kept.
        if (
            score >= best_score
            and (best is None or score > best_score)
            and _fuzzy_compatible(body, status, candidate)
        ):
            best, best_score = candidate, score
    return best


def _merged_metadata(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        value = None
    if isinstance(value, dict):
        return value
    return {"legacy_metadata": raw} if raw else {}


def _merge(
    db: sqlite3.Connection,
    row: sqlite3.Row,
    title: str,
    body: str,
    status: str,
    event_ids: list[str],
    metadata: dict[str, Any],
) -> str:
    """Append evidence and provenance; empty incoming fields never overwrite filled ones."""
    cited = list(dict.fromkeys([*(evidence_list(row["source_event_ids"]) or []), *event_ids]))
    merged = _merged_metadata(row["metadata"])
    for key, value in metadata.items():
        if key != "provenance" and _empty(merged.get(key)) and not _empty(value):
            merged[key] = value
    entry: dict[str, Any] = {
        "source_event_ids": list(event_ids),
        "status": status,
        "merged_at": utc_now(),
    }
    if metadata:
        entry["metadata"] = metadata
    trail = merged.get("provenance")
    if not isinstance(trail, list):
        if trail is not None:
            merged.setdefault("legacy_provenance", trail)  # Kept, never discarded.
        trail = []
    merged["provenance"] = [*trail, entry][-PROVENANCE_LIMIT:]
    db.execute(
        "UPDATE records SET title=?,body=?,status=?,source_event_ids=?,metadata=? "
        "WHERE record_id=?",
        (
            title if _empty(row["title"]) else row["title"],
            body if _empty(row["body"]) else row["body"],
            better_level(row["status"], status),
            json_text(cited),
            json_text(merged),
            row["record_id"],
        ),
    )
    return str(row["record_id"])


def _place_subject(
    db: sqlite3.Connection, record_id: str, subject_key: str, valid_from: str
) -> tuple[str | None, str | None]:
    """Newest fact wins: splice this fact into the subject's history chain.

    The chain reads oldest -> ... -> newest: each fact is closed at the next one's valid_from,
    names it in ``superseded_by``, and the next one holds a ``supersedes`` relation to it. A
    fact arriving late is spliced between its neighbours: the link from the next fact to the
    previous one is re-pointed at this fact (updated, never deleted). Returns this fact's
    ``(valid_to, superseded_by)``; both are None when it is the newest.
    """
    start = _at(valid_from)
    facts = db.execute(
        "SELECT record_id,valid_from,valid_to FROM records WHERE subject_key=? "
        "AND status NOT IN ('superseded','retracted')",
        (subject_key,),
    ).fetchall()
    epoch = "1970-01-01T00:00:00+00:00"
    later = [f for f in facts if _at(f["valid_from"] or epoch) > start]
    earlier = [f for f in facts if _at(f["valid_from"] or epoch) <= start]
    following = min(later, key=lambda f: _at(f["valid_from"])) if later else None
    linked = False
    if earlier:
        previous = max(earlier, key=lambda f: _at(f["valid_from"] or epoch))
        if previous["valid_to"] is None or _at(previous["valid_to"]) > start:
            db.execute(
                "UPDATE records SET valid_to=?,superseded_by=? WHERE record_id=?",
                (valid_from, record_id, previous["record_id"]),
            )
            db.execute(
                "INSERT INTO relations(relation_id,source_id,target_id,kind) VALUES(?,?,?,?)",
                (str(uuid.uuid4()), record_id, previous["record_id"], "supersedes"),
            )
            if following is not None:
                linked = (
                    db.execute(
                        "UPDATE relations SET target_id=? WHERE kind='supersedes' "
                        "AND source_id=? AND target_id=?",
                        (record_id, following["record_id"], previous["record_id"]),
                    ).rowcount
                    > 0
                )
    if following is None:
        return None, None
    if not linked:
        db.execute(
            "INSERT INTO relations(relation_id,source_id,target_id,kind) VALUES(?,?,?,?)",
            (str(uuid.uuid4()), following["record_id"], record_id, "supersedes"),
        )
    return str(following["valid_from"]), str(following["record_id"])


def _insert(
    db: sqlite3.Connection,
    record_id: str,
    values: dict[str, Any],
    supersedes: str | None,
    contradicts: str | None,
) -> None:
    valid_from = values["valid_from"]
    subject_key = values["subject_key"]
    if supersedes:
        db.execute(
            "UPDATE records SET status='superseded',superseded_by=?,"
            "valid_to=COALESCE(valid_to,?) WHERE record_id=?",
            (record_id, valid_from, supersedes),
        )
        db.execute(
            "INSERT INTO relations(relation_id,source_id,target_id,kind) VALUES(?,?,?,?)",
            (str(uuid.uuid4()), record_id, supersedes, "supersedes"),
        )
    if supersedes or contradicts:
        # These skip merging, so an identical current fact would hit the unique index.
        holder = _current_holder(db, values["content_key"])
        if holder is not None:
            raise ValueError(
                f"An identical current fact already exists (id {holder['record_id']}); "
                "merge or retract it first"
            )
    superseded_by: str | None = None
    if values["status"] in _CLOSED:
        # Stored already closed, as the v4 migration closes such rows: never a current fact.
        valid_to: str | None = valid_from
    elif subject_key:
        valid_to, superseded_by = _place_subject(db, record_id, subject_key, valid_from)
    else:
        valid_to = None
    db.execute(
        "INSERT INTO records(record_id,kind,title,body,status,source_event_ids,created_at,"
        "metadata,content_key,subject_key,valid_from,valid_to,superseded_by) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            record_id,
            values["kind"],
            values["title"],
            values["body"],
            values["status"],
            json_text(values["source_event_ids"]),
            utc_now(),
            json_text(values["metadata"]),
            values["content_key"],
            subject_key,
            valid_from,
            valid_to,
            superseded_by,
        ),
    )
    if contradicts:
        # Disputed rows hold no content key (as after the v4 migration): they never absorb a
        # merge, are never merged away, and never collide with a later identical fact.
        db.execute(
            "UPDATE records SET status='disputed',content_key=NULL WHERE record_id IN (?,?)",
            (record_id, contradicts),
        )
        db.execute(
            "INSERT INTO relations(relation_id,source_id,target_id,kind) VALUES(?,?,?,?)",
            (str(uuid.uuid4()), record_id, contradicts, "contradicts"),
        )


def record_decision(
    engine: Any,
    project_id: str,
    title: str,
    source_event_ids: list[str],
    status: str = "proposed",
    **kwargs: Any,
) -> dict[str, Any]:
    """The single write path for records; returns the stored row plus ``merged``.

    - An exact duplicate (same content key among current rows) merges, appending evidence and
      never lowering a level. A fuzzy (near-identical) merge needs similarity >= 0.9 and never
      joins facts that could differ in meaning: confirmed facts, a higher incoming level, a
      negation/polarity difference or different numbers all keep the facts apart.
    - Within one subject the newest ``valid_from`` wins and history is kept as a chain.
    - ``supersedes=`` closes its target. ``contradicts=`` marks both rows disputed (they then
      hold no content key). When both rows share a subject, newest-wins still applies: the
      older is closed with ``superseded_by`` pointing at the newer, which stays current, so
      the dispute stays visible on the current row. Across different subjects (or none),
      each subject keeps its own newest-wins and both rows stay current.
    - With ``supersedes=`` or ``contradicts=``, a body that another current fact already
      holds raises ValueError naming that record.
    """
    require_text(title, "title")
    origin = kwargs.pop("_origin", None)
    if status not in STATUSES or not source_event_ids:
        raise ValueError("Decision requires valid status and project evidence")
    if status == "observed" and origin is not _HOOK_ORIGIN:
        raise ValueError("Level observed is written only by hooks; use proposed or confirmed")
    subject_key = kwargs.get("subject_key")
    if subject_key is not None:
        require_text(subject_key, "subject_key")
        if len(subject_key) > MAX_SUBJECT_KEY_LENGTH:
            raise ValueError(f"subject_key must be at most {MAX_SUBJECT_KEY_LENGTH} characters")
        if subject_key.startswith(CONDENSED_PREFIX) and origin is not _CONDENSE_ORIGIN:
            # Condensed summaries are derived and deleted on rebuild; nothing else may hold one.
            raise ValueError(f"subject_key prefix {CONDENSED_PREFIX!r} is reserved for condense")
    valid_from = _timestamp(kwargs.get("valid_from"))
    shared_db = kwargs.pop("_db", None)
    if shared_db is not None and not isinstance(shared_db, sqlite3.Connection):
        raise ValueError("Invalid shared connection")
    with nullcontext(shared_db) if shared_db is not None else engine.connect(project_id) as db:
        if shared_db is None:
            db.execute("BEGIN IMMEDIATE")
        rows = []
        for event_id in source_event_ids:
            row = db.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
            if row is None:
                raise ValueError("Evidence does not belong to project")
            if "quarantined" in row.keys() and row["quarantined"]:  # noqa: SIM118 (sqlite3.Row)
                raise ValueError("Evidence is quarantined (a secret was found) and cannot be cited")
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
        kind = kwargs.get("kind", "decision")
        body = redact(kwargs.get("body", title))
        metadata = redact(kwargs.get("metadata", {}))
        # Empty text and disputed facts carry no key, exactly as the v4 migration leaves them.
        keyed = status != "disputed" and isinstance(body, str) and dedupe.normalise(body)
        values = {
            "kind": kind,
            "title": redact(title),
            "body": body,
            "status": status,
            "source_event_ids": source_event_ids,
            "metadata": metadata,
            "content_key": dedupe.content_key(kind, body, subject_key) if keyed else None,
            "subject_key": subject_key,
            "valid_from": valid_from,
        }
        mergeable = status in LEVEL_RANK and not supersedes and not contradicts

        def duplicate_of() -> sqlite3.Row | None:
            if not mergeable:
                return None
            return _find_duplicate(db, kind, values["content_key"], body, subject_key, status)

        record_id = str(uuid.uuid4())
        duplicate = duplicate_of()
        if duplicate is None:
            db.execute("SAVEPOINT record_insert")
            try:
                _insert(db, record_id, values, supersedes, contradicts)
            except sqlite3.IntegrityError:
                # Another writer stored the same current fact after our lookup (possible only
                # through a shared connection without a write lock): merge into it instead.
                db.execute("ROLLBACK TO record_insert")
                db.execute("RELEASE record_insert")
                duplicate = duplicate_of()
                if duplicate is None:
                    raise
            except BaseException:
                # Leave a shared connection's transaction exactly as it was before this call.
                db.execute("ROLLBACK TO record_insert")
                db.execute("RELEASE record_insert")
                raise
            else:
                db.execute("RELEASE record_insert")
        if duplicate is not None:
            record_id = _merge(
                db, duplicate, values["title"], body, status, source_event_ids, metadata
            )
        increment_revision(db)
        _bump_records_revision(db)
        row = dict(db.execute("SELECT * FROM records WHERE record_id=?", (record_id,)).fetchone())
    row["source_event_ids"] = json.loads(row["source_event_ids"])
    row["merged"] = duplicate is not None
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
    if kind not in RECORD_KINDS:
        raise ValueError("Unsupported record kind")
    return record_decision(engine, project_id, title, source_event_ids, status, kind=kind, **kwargs)


def record_observation(
    engine: Any, project_id: str, kind: str, title: str, body: str, evidence_ref: str
) -> str:
    """Machine evidence (test results, verify proofs, diffs) recorded by hooks; level observed.

    Never exposed to the model: the CLI, MCP tools and extraction cannot create observed records.
    Dedupe is by content (kind, body), not by evidence_ref: the same text recorded under a new
    evidence_ref merges into the existing row and adds the new event as evidence.
    Inputs are validated before the hook event is written, so a rejected call leaves no event.
    """
    if kind not in RECORD_KINDS:
        raise ValueError("Unsupported record kind")
    require_text(title, "title")
    require_text(body, "body")
    require_text(evidence_ref, "evidence_ref")
    event = engine.record_event(
        project_id,
        {
            "source": "hook",
            "session_id": "observations",
            "source_id": evidence_ref,
            "role": "tool",
            "body": body,
            "metadata": {"observation": True},
        },
    )
    return str(
        record_record(
            engine,
            project_id,
            kind,
            title,
            [event["event_id"]],
            "observed",
            body=body,
            _origin=_HOOK_ORIGIN,
        )["record_id"]
    )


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


def _condense_plan(
    db: sqlite3.Connection, topic: str | None
) -> tuple[dict[str, Any], list[tuple[str, list[dict[str, Any]], int, str]]]:
    """Group current records by router topic; return the result so far and topics to build.

    Members are current records whose subject is not ``condensed:``, so a condensed summary
    never becomes a member of another. Records the user wrote with kind ``summary`` are
    ordinary facts and can be members. Disputed records stay members (marked in the
    summary). A topic is rebuilt only when its members' hash differs from the summary's.
    A topic whose reserved subject is held by a current row condense did not make (an old
    or imported store, written before the prefix was reserved) is skipped untouched:
    writing there would close that fact by newest-wins and later delete its successor.
    """
    from .routing import topics

    members_all = [
        dict(row)
        for row in db.execute(
            "SELECT record_id,kind,title,body,status,source_event_ids,content_key,created_at "
            f"FROM records WHERE {CURRENT} AND NOT ({CONDENSED_SUBJECT}) "
            "ORDER BY created_at,rowid"
        )
    ]
    existing: dict[str, Any] = {}
    user_held: set[str] = set()
    # Every row newest-wins would splice the next summary against (current or closed history).
    for row in db.execute(
        f"SELECT subject_key,kind,metadata,valid_to FROM records WHERE {STATUS_CURRENT} "
        f"AND {CONDENSED_SUBJECT}"
    ):
        condensed = _merged_metadata(row["metadata"]).get("condensed")
        if row["kind"] != "summary" or not isinstance(condensed, dict):
            user_held.add(row["subject_key"])
        elif row["valid_to"] is None:
            existing[row["subject_key"]] = condensed
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in members_all:
        for name in topics(f"{row['title'] or ''} {row['body']}"):
            groups.setdefault(name, []).append(row)
    result: dict[str, Any] = {"built": [], "unchanged": [], "below_threshold": [], "skipped": []}
    plan = []
    for name in [topic] if topic else sorted(groups):
        members = groups.get(name, [])
        lines = sum(len(str(m["body"]).splitlines()) or 1 for m in members)
        if lines <= CONDENSE_LINES:
            result["below_threshold"].append(name)
            continue
        if CONDENSED_PREFIX + name in user_held:
            result["skipped"].append({"topic": name, "reason": USER_HELD_REASON})
            continue
        digest = hashlib.sha256(
            json_text(
                [
                    [m["record_id"], m["content_key"], m["status"], m["source_event_ids"]]
                    for m in members
                ]
            ).encode()
        ).hexdigest()
        if existing.get(CONDENSED_PREFIX + name, {}).get("members_hash") == digest:
            result["unchanged"].append(name)
        else:
            plan.append((name, members, lines, digest))
    return result, plan


def _delete_replaced_summaries(db: sqlite3.Connection, subject: str) -> int:
    """Delete closed condensed summaries replaced by a newer summary of the same topic.

    Only derived rows qualify: kind summary, the reserved subject, closed, carrying condense
    metadata, and superseded by a condense summary of the same subject. A row that any
    surviving record still names in ``superseded_by`` is kept, so no row is left pointing at
    a deleted one. Relations touching a deleted summary go with it, including a user's
    relation that targets it (dangling-relation cleanup). Members and every other record
    are never touched.
    """
    derived = (
        "{0}.kind='summary' AND CASE WHEN json_valid({0}.metadata) "
        "THEN json_extract({0}.metadata,'$.condensed.members_hash') END IS NOT NULL"
    )
    candidates = {
        row[0]
        for row in db.execute(
            "SELECT old.record_id FROM records old JOIN records new "
            "ON new.record_id=old.superseded_by WHERE old.subject_key=? "
            "AND old.valid_to IS NOT NULL AND new.subject_key=old.subject_key "
            f"AND {derived.format('old')} AND {derived.format('new')}",
            (subject,),
        )
    }
    pointers = {
        row[0]: row[1]
        for row in db.execute(
            "SELECT record_id,superseded_by FROM records WHERE superseded_by IN "
            "(SELECT value FROM json_each(?))",
            (json_text(sorted(candidates)),),
        )
    }
    # Drop any candidate still named by a row that stays, until the set is stable.
    while True:
        pinned = {target for source, target in pointers.items() if source not in candidates}
        if not pinned & candidates:
            break
        candidates -= pinned
    stale = sorted(candidates)
    if stale:
        marks = ",".join("?" for _ in stale)
        db.execute(
            f"DELETE FROM relations WHERE source_id IN ({marks}) OR target_id IN ({marks})",
            [*stale, *stale],
        )
        db.execute(f"DELETE FROM records WHERE record_id IN ({marks})", stale)
    return len(stale)


def _write_summary(
    engine: Any,
    project_id: str,
    db: sqlite3.Connection,
    name: str,
    members: list[dict[str, Any]],
    lines: int,
    digest: str,
) -> str | None:
    """Write one topic's summary through record_decision; None when no evidence is citable."""
    cited = list(
        dict.fromkeys(e for m in members for e in evidence_list(m["source_event_ids"]) or [])
    )
    # Quarantined (or missing) events cannot be cited; leave them out of the union.
    usable = {
        row[0]
        for row in db.execute(
            "SELECT event_id FROM events WHERE quarantined=0 "
            "AND event_id IN (SELECT value FROM json_each(?))",
            (json_text(cited),),
        )
    }
    cited = [event_id for event_id in cited if event_id in usable]
    if not cited:
        return None
    ordered = sorted(
        members,
        key=lambda m: (LEVEL_RANK.get(m["status"], len(LEVEL_RANK)), m["created_at"] or ""),
    )
    # The hash is in the body so a rebuilt summary never exact-merges into the one it replaces.
    header = f"Condensed {name}: {len(members)} current records ({lines} lines)."
    body = [f"{header} Members hash {digest[:16]}.", ""]
    body += [
        f"- [{m['kind']}/{m['status']}] {' '.join(str(m['title'] or '').split())[:120]} "
        f"(fetch:{m['record_id']})"
        for m in ordered[:CONDENSE_SHOWN]
    ]
    if len(ordered) > CONDENSE_SHOWN:
        body.append(f"- ... {len(ordered) - CONDENSE_SHOWN} more members in metadata")
    subject = CONDENSED_PREFIX + name
    # Newest-wins orders by valid_from: with a clock behind the current summary's, the new one
    # would be born closed (and then deleted), churning every Stop. Always sort after it.
    valid_from = _at(utc_now())
    current = db.execute(
        "SELECT valid_from FROM records WHERE subject_key=? AND valid_to IS NULL", (subject,)
    ).fetchone()
    if current is not None and current["valid_from"]:
        valid_from = max(valid_from, _at(current["valid_from"]) + timedelta(microseconds=1))
    summary = record_record(
        engine,
        project_id,
        "summary",
        f"Condensed {name} ({len(members)} records)",
        cited,
        "proposed",
        body="\n".join(body),
        subject_key=subject,
        valid_from=valid_from.isoformat(),
        metadata={
            "condensed": {
                "topic": name,
                "members": [m["record_id"] for m in members],
                "disputed": [m["record_id"] for m in members if m["status"] == "disputed"],
                "members_hash": digest,
            }
        },
        _db=db,
        _origin=_CONDENSE_ORIGIN,
    )
    _delete_replaced_summaries(db, subject)
    return str(summary["record_id"])


def _mark_scanned(db: sqlite3.Connection, records_revision: str) -> None:
    if _metadata_value(db, CONDENSE_MARK_KEY) != records_revision:
        db.execute(
            "INSERT INTO metadata(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (CONDENSE_MARK_KEY, records_revision),
        )


def condense(
    engine: Any, project_id: str, topic: str | None = None, incremental: bool = False
) -> dict[str, Any]:
    """Summarise router topics whose current records exceed CONDENSE_LINES body lines.

    Each summary is one ``summary`` record (subject ``condensed:<topic>``) listing its members
    with fetch pointers and citing the union of their usable evidence. Unchanged members mean
    no write. The scan is read-only, and the write lock is taken only when some topic must be
    rebuilt (the plan is re-checked under it, so concurrent runs build each summary once).

    ``incremental`` (the Stop hook) skips the scan entirely while no record has been written
    since the last full scan, returning ``records_unchanged: True``. Skipped topics are listed
    as ``{topic, reason}``.
    """
    from .routing import VOCABULARY

    if topic is not None and topic not in {*VOCABULARY, "general"}:
        raise ValueError(f"Unknown topic {topic!r}; use a router topic")
    with engine.connect(project_id) as db:
        db.execute("BEGIN")
        # Read before the scan, inside one snapshot: a later write always triggers a rescan.
        seen = _metadata_value(db, RECORDS_REVISION_KEY) or "0"
        if incremental and topic is None and _metadata_value(db, CONDENSE_MARK_KEY) == seen:
            return {
                "built": [],
                "unchanged": [],
                "below_threshold": [],
                "skipped": [],
                "records_unchanged": True,
            }
        result, plan = _condense_plan(db, topic)
    if not plan:
        if topic is None:
            with engine.connect(project_id) as db:
                _mark_scanned(db, seen)
        return result
    with engine.connect(project_id) as db:
        db.execute("BEGIN IMMEDIATE")
        result, plan = _condense_plan(db, topic)
        for name, members, lines, digest in plan:
            record_id = _write_summary(engine, project_id, db, name, members, lines, digest)
            if record_id is None:
                result["skipped"].append({"topic": name, "reason": "no citable evidence"})
            else:
                result["built"].append(
                    {"topic": name, "record_id": record_id, "members": len(members)}
                )
        if topic is None:
            # Under the write lock, so this revision includes exactly our own writes.
            _mark_scanned(db, _metadata_value(db, RECORDS_REVISION_KEY) or "0")
    return result


# How long forget waits for readers to finish before giving up on truncating the WAL.
WAL_TRUNCATE_SECONDS = 10.0


def _stored_json(raw: Any) -> Any:
    """A stored JSON column; None when the text is not JSON (such a value is left as stored)."""
    if raw is None or raw == "":
        return {}
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _mentions(raw: Any, events: set[str]) -> bool:
    return isinstance(raw, str) and any(event in raw for event in events)


def _event_refs(value: Any) -> set[str]:
    """Event ids cited inside a metadata object: ``event_id`` keys and ``source_event_ids``."""
    found: set[str] = set()
    if isinstance(value, dict):
        if isinstance(value.get("event_id"), str):
            found.add(value["event_id"])
        cited = value.get("source_event_ids")
        if isinstance(cited, list):
            found |= {item for item in cited if isinstance(item, str)}
        for item in value.values():
            found |= _event_refs(item)
    elif isinstance(value, list):
        for item in value:
            found |= _event_refs(item)
    return found


def _cites_only(item: dict[str, Any], events: set[str]) -> bool:
    """An evidence entry naming only forgotten events (its quote goes with it)."""
    if isinstance(item.get("event_id"), str) and item["event_id"] in events:
        return True
    cited = item.get("source_event_ids")
    return (
        isinstance(cited, list)
        and bool(cited)
        and all(isinstance(event, str) and event in events for event in cited)
    )


def _scrub(value: Any, events: set[str]) -> Any:
    """Drop evidence entries naming forgotten events (quotes included) and their bare ids.

    An entry citing only forgotten events goes; ``source_event_ids`` lists that also cite
    kept events lose just the forgotten ids. Provenance, legacy provenance and extraction
    evidence are all metadata objects, scrubbed at any depth.
    """
    if isinstance(value, dict):
        kept: dict[str, Any] = {}
        for key, item in value.items():
            if key == "source_event_ids" and isinstance(item, list):
                kept[key] = [
                    event for event in item if not (isinstance(event, str) and event in events)
                ]
            elif not (isinstance(item, dict) and _cites_only(item, events)):
                kept[key] = _scrub(item, events)
        return kept
    if isinstance(value, list):
        return [
            _scrub(item, events)
            for item in value
            if not (isinstance(item, dict) and _cites_only(item, events))
            and not (isinstance(item, str) and item in events)
        ]
    return value


def _scrubbed_text(raw: Any, events: set[str]) -> str | None:
    """The scrubbed JSON for a stored metadata value that names a forgotten event, else None."""
    if not events or not _mentions(raw, events):
        return None
    value = _stored_json(raw)
    if value is None:
        return None  # Not JSON: there is no structure to scrub, so it is left as stored.
    if isinstance(value, dict) and _cites_only(value, events):
        return json_text({})
    return json_text(_scrub(value, events))


def _with_revisions(db: sqlite3.Connection, seeds: set[str]) -> set[str]:
    """Stored events sharing a source message (source, session, source id) with a seed.

    Identity columns are compared as stored, so keyed (``redacted:<sha>``) values match their
    own revisions, and quarantined revisions are included.
    """
    if not seeds:
        return set()
    return {
        row[0]
        for row in db.execute(
            "SELECT b.event_id FROM events a JOIN events b ON a.source=b.source "
            "AND a.session_id=b.session_id AND a.source_id=b.source_id "
            "WHERE a.event_id IN (SELECT value FROM json_each(?))",
            (json_text(sorted(seeds)),),
        )
    }


def _people(db: sqlite3.Connection, target: str) -> list[sqlite3.Row]:
    """Person entities whose id is the target or whose name equals it, ignoring case."""
    wanted = " ".join(target.split()).casefold()
    return [
        row
        for row in db.execute(
            "SELECT entity_id,name,kind,metadata FROM entities WHERE lower(kind)='person' "
            "ORDER BY rowid"
        )
        if row["entity_id"] == target
        or (isinstance(row["name"], str) and " ".join(row["name"].split()).casefold() == wanted)
    ]


def _derived_summary(row: dict[str, Any]) -> bool:
    """A summary written by condense: derived data, rebuilt by the next condense."""
    meta = _stored_json(row["metadata"])
    condensed = meta.get("condensed") if isinstance(meta, dict) else None
    return (
        row["kind"] == "summary"
        and str(row["subject_key"] or "").startswith(CONDENSED_PREFIX)
        and isinstance(condensed, dict)
        and bool(condensed.get("members_hash"))
    )


def _summary_members(row: dict[str, Any]) -> set[str]:
    meta = _stored_json(row["metadata"])
    members = meta.get("condensed", {}).get("members") if isinstance(meta, dict) else None
    return {m for m in members if isinstance(m, str)} if isinstance(members, list) else set()


def _forgotten_records(
    every: dict[str, dict[str, Any]], records: set[str], gone: set[str]
) -> set[str]:
    """The target plus every record left without evidence, and the summaries listing them."""
    found = set(records)
    for record_id, row in every.items():
        cited = evidence_list(row["source_event_ids"])
        if cited is None:
            # Malformed evidence naming a forgotten event cannot be separated from it.
            if _mentions(row["source_event_ids"], gone):
                found.add(record_id)
        elif cited and set(cited) <= gone:
            found.add(record_id)
    # A condensed summary listing a forgotten record goes, with its topic's whole derived
    # history (older summaries of that topic), so the next condense rebuilds it cleanly.
    topics_hit = {
        row["subject_key"]
        for record_id, row in every.items()
        if _derived_summary(row) and (record_id in found or _summary_members(row) & found)
    }
    found |= {
        record_id
        for record_id, row in every.items()
        if _derived_summary(row) and row["subject_key"] in topics_hit
    }
    return found


def _successor(every: dict[str, dict[str, Any]], records: set[str], start: str) -> str | None:
    """The first surviving record along a superseded_by chain that passes forgotten records."""
    seen: set[str] = set()
    current: str | None = start
    while current in records and current not in seen:
        seen.add(current)
        current = every.get(current, {}).get("superseded_by")
    return current if current in every and current not in records else None


def _record_updates(
    every: dict[str, dict[str, Any]], records: set[str], gone: set[str]
) -> tuple[dict[str, dict[str, Any]], list[tuple[str, str]]]:
    """Column changes for surviving records, and new (successor, record) supersedes links.

    A surviving record loses forgotten evidence ids and metadata entries. One whose
    ``superseded_by`` names a forgotten record is re-linked to the next surviving record of
    that chain (with a new ``supersedes`` relation), or cleared when none survives. It is
    never reopened: ``valid_to`` and ``status`` stay as they are, so a forgotten newest fact
    does not bring back the fact it replaced, and history keeps a gap where it was.
    """
    updates: dict[str, dict[str, Any]] = {}
    links: list[tuple[str, str]] = []
    for record_id, row in every.items():
        if record_id in records:
            continue
        change: dict[str, Any] = {}
        cited = evidence_list(row["source_event_ids"])
        if cited is not None and set(cited) & gone:
            change["source_event_ids"] = json_text([e for e in cited if e not in gone])
        meta = _scrubbed_text(row["metadata"], gone)
        if meta is not None and meta != row["metadata"]:
            change["metadata"] = meta
        if row["superseded_by"] in records:
            successor = _successor(every, records, row["superseded_by"])
            change["superseded_by"] = successor
            if successor is not None:
                links.append((successor, record_id))
        if change:
            updates[record_id] = change
    return updates, links


def _forget_plan(db: sqlite3.Connection, target: str) -> dict[str, Any]:
    record = db.execute(
        "SELECT record_id,kind,subject_key,source_event_ids,metadata FROM records "
        "WHERE record_id=?",
        (target,),
    ).fetchone()
    people = [] if record else _people(db, target)
    if record is None and not people:
        if db.execute("SELECT 1 FROM forget_log WHERE target_id=?", (target,)).fetchone():
            # Deleted by an earlier forget: --yes only reruns the physical removal (its retry).
            return _empty_plan("already forgotten")
        raise ValueError("Nothing to forget: no record id or person matches the target")
    seeds: set[str] = set()
    kind = "person" if people else "record"
    # A condensed summary cites its members' evidence; forgetting it must not take that
    # evidence (and so the members) with it. Only the summary goes; condense rebuilds it
    # from the members, so forget a member (or a person) to remove the text itself.
    if record is not None and _derived_summary(dict(record)):
        kind = "condensed summary"
    elif record is not None:
        seeds = set(evidence_list(record["source_event_ids"]) or [])
    for person in people:
        seeds |= _event_refs(_stored_json(person["metadata"]))
    events = _with_revisions(db, seeds)
    # Cited ids with no stored event are scrubbed too; only stored events are counted.
    gone = events | seeds
    every = {
        row["record_id"]: dict(row)
        for row in db.execute(
            "SELECT record_id,kind,title,subject_key,source_event_ids,metadata,superseded_by "
            "FROM records ORDER BY rowid"
        )
    }
    records = _forgotten_records(every, {record["record_id"]} if record else set(), gone)
    updates, links = _record_updates(every, records, gone)
    entities = {person["entity_id"] for person in people}
    names: dict[str, Any] = {}
    scrubbed: list[tuple[str, str, str, str]] = []
    for row in db.execute("SELECT entity_id,metadata,name FROM entities ORDER BY rowid").fetchall():
        names[row[0]] = row[2]
        if row[0] in entities:
            continue
        refs = _event_refs(_stored_json(row[1]))
        if refs and refs <= gone:
            entities.add(row[0])
        elif (meta := _scrubbed_text(row[1], gone)) is not None and meta != row[1]:
            scrubbed.append(("entities", "entity_id", row[0], meta))
    nodes = records | entities
    relations: set[str] = set()
    for row in db.execute("SELECT relation_id,source_id,target_id,metadata FROM relations"):
        refs = _event_refs(_stored_json(row[3]))
        if row[1] in nodes or row[2] in nodes or (refs and refs <= gone):
            relations.add(row[0])
        elif (meta := _scrubbed_text(row[3], gone)) is not None and meta != row[3]:
            scrubbed.append(("relations", "relation_id", row[0], meta))
    # The target first, then rowid order: what the user reads in the preview.
    position = {rid: index for index, rid in enumerate(every)}
    ordered = sorted(records, key=lambda rid: (rid != target, position[rid]))
    details = {
        "people": _bounded(
            [{"id": p["entity_id"], "name": p["name"], "kind": p["kind"]} for p in people]
        ),
        "records": _bounded(
            [
                {"id": rid, "kind": every[rid]["kind"], "title": every[rid]["title"]}
                for rid in ordered
            ]
        ),
        "entities": _bounded([{"id": eid, "name": names[eid]} for eid in names if eid in entities]),
    }
    return {
        "target": kind,
        "people": people,
        "records": records,
        "entities": entities,
        "relations": relations,
        "events": events,
        "gone": gone,
        "updates": updates,
        "links": links,
        "scrubbed": scrubbed,
        "details": details,
    }


# The preview and the result name at most this many people, records and entities each.
DETAIL_LIMIT = 50


def _bounded(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"shown": items[:DETAIL_LIMIT], "more": max(0, len(items) - DETAIL_LIMIT)}


def _empty_plan(kind: str) -> dict[str, Any]:
    nothing: set[str] = set()
    return {
        "target": kind,
        "people": [],
        "records": nothing,
        "entities": nothing,
        "relations": nothing,
        "events": nothing,
        "gone": nothing,
        "updates": {},
        "links": [],
        "scrubbed": [],
        "details": {name: _bounded([]) for name in ("people", "records", "entities")},
    }


def _ids(values: set[str]) -> list[tuple[str]]:
    return [(value,) for value in sorted(values)]


def _scrub_receipts(db: sqlite3.Connection, deleted: set[str]) -> None:
    """Completed extraction receipts drop the ids (and merge notes) of deleted rows."""
    for batch_id, raw in db.execute(
        "SELECT batch_id,receipt FROM extraction_batches WHERE receipt IS NOT NULL"
    ).fetchall():
        receipt = _stored_json(raw)
        if not isinstance(receipt, dict) or not _mentions(raw, deleted):
            continue
        for key in ("record_ids", "entity_ids", "relation_ids"):
            if isinstance(receipt.get(key), list):
                receipt[key] = [item for item in receipt[key] if item not in deleted]
        notes = receipt.get("merged_self_relation")
        if isinstance(notes, list):
            receipt["merged_self_relation"] = [
                note
                for note in notes
                if not (isinstance(note, dict) and note.get("record_id") in deleted)
            ]
        db.execute(
            "UPDATE extraction_batches SET receipt=? WHERE batch_id=?",
            (json_text(receipt), batch_id),
        )


_FETCH = "fetch:"  # retrieval's event and record pointer locators


def _person_forms(name: str) -> set[str]:
    """Lower-case whole forms of a person's name as people-file locators spell it: heading
    text, or a file stem joined with -, _ or nothing."""
    words = name.lower().split()
    if not words:
        return set()
    return {" ".join(words), "-".join(words), "_".join(words), "".join(words)}


def _names_person(entry: str, forms: set[str]) -> bool:
    """A people locator naming the person: under a `people/` folder, the file stem or the
    per-person folder right below `people/` is a name form, or one heading segment (split on
    `>`) contains the name as whole words (`Team > Ann Lee (PM)`). Never a substring of a
    word, a bare id or a `fetch:` locator."""
    if not forms or entry.startswith(_FETCH):
        return False
    path, _, heading = entry.partition("#")
    parts = path.split("/")
    if "people" not in parts[:-1]:
        return False
    below = parts[parts.index("people") + 1 :]
    names = {Path(path).stem.lower(), *(part.lower() for part in below[:1])}
    if names & forms:
        return True
    spoken = [form for form in forms if " " in form or "-" not in form and "_" not in form]
    for part in heading.split(">"):
        text = " ".join(part.lower().split())
        if any(re.search(r"(?<!\w)" + re.escape(form) + r"(?!\w)", text) for form in spoken):
            return True
    return False


def _scrub_retrievals(
    db: sqlite3.Connection,
    gone: set[str],
    ids: set[str] | None = None,
    names: list[str] | None = None,
) -> None:
    """Delivered-context receipts drop forgotten event, record and entity ids (bare or as
    `fetch:<id>` locators) and, for forgotten people, their people-file locators."""
    names = names or []
    forgotten = set(gone) | (ids or set())
    forms: set[str] = set().union(*(_person_forms(name) for name in names))

    def dropped(entry: Any) -> bool:
        text = str(entry)
        return text.removeprefix(_FETCH) in forgotten or _names_person(text, forms)

    for retrieval_id, raw in db.execute(
        "SELECT retrieval_id,evidence_ids FROM retrievals WHERE evidence_ids IS NOT NULL"
    ).fetchall():
        cited = evidence_list(raw)
        if cited is not None and any(dropped(entry) for entry in cited):
            db.execute(
                "UPDATE retrievals SET evidence_ids=? WHERE retrieval_id=?",
                (json.dumps([entry for entry in cited if not dropped(entry)]), retrieval_id),
            )


def _scrub_processing(db: sqlite3.Connection, gone: set[str]) -> None:
    """Optional provider-processing tables (created on first use) drop forgotten events."""
    tables = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
            "('processed_events','processing_skips','processing_runs')"
        )
    }
    for table in ("processed_events", "processing_skips"):
        if table in tables:
            db.executemany(f"DELETE FROM {table} WHERE event_id=?", _ids(gone))
    if "processing_runs" not in tables:
        return
    for run_id, raw in db.execute(
        "SELECT run_id,event_ids FROM processing_runs WHERE event_ids IS NOT NULL"
    ).fetchall():
        cited = evidence_list(raw)
        if cited is not None and set(cited) & gone:
            db.execute(
                "UPDATE processing_runs SET event_ids=? WHERE run_id=?",
                (json_text([event for event in cited if event not in gone]), run_id),
            )


def _log_forgotten(db: sqlite3.Connection, plan: dict[str, Any]) -> None:
    """The only trace forget keeps: each deleted record or entity id and the time."""
    now = utc_now()
    db.executemany(
        "INSERT INTO forget_log(target_id,forgotten_at) VALUES(?,?)",
        [(value, now) for value in sorted(plan["records"] | plan["entities"])],
    )


def _forget_apply(db: sqlite3.Connection, plan: dict[str, Any]) -> None:
    db.executemany("DELETE FROM records WHERE record_id=?", _ids(plan["records"]))
    db.executemany("DELETE FROM entities WHERE entity_id=?", _ids(plan["entities"]))
    db.executemany("DELETE FROM relations WHERE relation_id=?", _ids(plan["relations"]))
    for table in ("events", "events_fts", "extraction_chunks", "extraction_events"):
        db.executemany(f"DELETE FROM {table} WHERE event_id=?", _ids(plan["gone"]))
    for record_id, change in plan["updates"].items():
        columns = sorted(change)  # Fixed column names from _record_updates, never input.
        db.execute(
            f"UPDATE records SET {','.join(f'{c}=?' for c in columns)} WHERE record_id=?",
            [*(change[c] for c in columns), record_id],
        )
    db.executemany(
        "INSERT INTO relations(relation_id,source_id,target_id,kind) VALUES(?,?,?,'supersedes')",
        [(str(uuid.uuid4()), source, target) for source, target in plan["links"]],
    )
    for table, key, identity, meta in plan["scrubbed"]:
        db.execute(f"UPDATE {table} SET metadata=? WHERE {key}=?", (meta, identity))
    _scrub_receipts(db, plan["records"] | plan["entities"] | plan["relations"])
    _scrub_retrievals(
        db,
        plan["gone"],
        plan["records"] | plan["entities"],
        [str(person["name"] or "") for person in plan["people"]],
    )
    _scrub_processing(db, plan["gone"])
    _log_forgotten(db, plan)
    db.execute("INSERT INTO events_fts(events_fts) VALUES('optimize')")
    # The records_fts triggers already dropped deleted records; this empties the pointer index
    # and shown set (they can name forgotten titles and ids) and merges the FTS segments.
    purge_derived_search(db)
    increment_revision(db)
    # Records changed outside record_decision: condense must not skip its next scan.
    _bump_records_revision(db)


def truncate_wal(db: sqlite3.Connection) -> bool:
    """Checkpoint and truncate the WAL (old page images); readers can delay it briefly.

    Shared by forget and slim (the two commands that rewrite the store file)."""
    deadline = time.monotonic() + WAL_TRUNCATE_SECONDS
    db.execute("PRAGMA busy_timeout=100")  # Retried below until the deadline.
    while True:
        busy = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        if not busy:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _scrub_projection(engine: Any, project_id: str) -> tuple[bool, str]:
    """Republish only the current wiki revision and refresh (or drop) the context graph.

    Returns (complete, description); never raises: it runs after the deletion committed.
    """
    from .context_graph import refresh_context_graph
    from .routing import republish_clean

    try:
        republish_clean(engine, project_id)
    except Exception as exc:  # noqa: BLE001 - reported; the deletion has already committed
        return False, f"projection not republished ({type(exc).__name__}: {exc})"
    try:
        refresh_context_graph(engine, project_id)
        return True, "refreshed"
    except Exception as exc:  # noqa: BLE001 - reported; the deletion has already committed
        graph = engine.project_root(project_id) / ".project-memory/context/.ua/knowledge-graph.json"
        try:
            if graph.is_file() and not graph.is_symlink():
                graph.unlink()  # Derived index that may still quote forgotten text.
        except OSError as error:
            return False, f"stale context graph not removed ({type(error).__name__})"
        return True, f"context graph not rebuilt ({type(exc).__name__}); run project-context graph"


def _backups(memory: Path) -> list[str]:
    """Copies forget never modifies: they keep the forgotten text until the user removes them."""
    try:
        snapshots = memory / "backups"
        return sorted(
            [
                *(str(path) for path in memory.glob("*.pre-v*.sqlite")),
                *(str(path) for path in memory.glob("*.pre-v*.sqlite.*.partial")),
                *(str(path) for path in snapshots.glob("*") if path.is_dir()),
            ]
        )
    except OSError as exc:
        return [f"backups not listed ({type(exc).__name__}); check {memory}"]


def _physically_remove(engine: Any, project_id: str) -> dict[str, Any]:
    """After the deletion commits: rewrite the file, empty the WAL, republish the projection.

    Never raises: every failure is reported, and ``physical_removal_complete`` is False until
    the derived search sweep (records_fts, pointer index, shown set), VACUUM, the WAL
    truncation and the projection all succeed (rerun forget --yes to retry).
    Backups are reported, never modified: migration copies (memory.pre-v*.sqlite and their
    staging .partial files) and user snapshots under backups/.
    """
    result: dict[str, Any] = {
        "vacuumed": False,
        "wal_truncated": False,
        "derived_search_clean": False,
    }
    try:
        with closing(engine.connect(project_id)) as db:
            db.execute("PRAGMA secure_delete=ON")
            try:
                # Also the retry path: repairs search rows that outlived their record.
                with db:
                    result["derived_search_clean"] = purge_derived_search(db)
            except sqlite3.Error as exc:
                result["derived_search_error"] = f"{type(exc).__name__}: {exc}"
            try:
                db.execute("VACUUM")
                result["vacuumed"] = True
            except sqlite3.Error as exc:
                result["vacuum_error"] = f"{type(exc).__name__}: {exc}"
            result["wal_truncated"] = truncate_wal(db)
    except Exception as exc:  # noqa: BLE001 - reported; the deletion has already committed
        result.setdefault("vacuum_error", f"{type(exc).__name__}: {exc}")
    projected, result["projection"] = _scrub_projection(engine, project_id)
    # The space's profile file (profiles/<space>.md) is a copy of confirmed facts: rewrite it.
    result["profile_rewritten"] = False
    try:
        write_profile(engine, project_id)
        result["profile_rewritten"] = True
    except Exception as exc:  # noqa: BLE001 - reported; the deletion has already committed
        result["profile_error"] = type(exc).__name__
    result["backups_untouched"] = _backups(engine.project_root(project_id) / ".project-memory")
    result["physical_removal_complete"] = bool(
        result["vacuumed"]
        and result["wal_truncated"]
        and result["derived_search_clean"]
        and projected
        and result["profile_rewritten"]
    )
    return result


def forget(engine: Any, project_id: str, target: str, dry_run: bool = False) -> dict[str, Any]:
    """Permanently delete a record or a person, its source messages and what derives from them.

    ``target`` is a record id, or a person given as an entity id or a name (case-insensitive;
    every person with that name matches). Deleted: the target; every revision of its source
    messages (FTS rows, extraction chunks and checkpoints included); records left without
    evidence; condensed summaries listing a deleted record (with their topic's derived
    history); entities and relations sourced only from forgotten events; relations touching
    deleted rows. Surviving rows lose forgotten evidence ids and metadata entries. Only
    ``forget_log(target_id, forgotten_at)`` is kept. The plan and the deletion run in one
    write transaction (all or nothing); VACUUM, WAL truncation and the projection rebuild
    run after it commits. ``dry_run`` only counts, under a read transaction.

    A target found only in ``forget_log`` reruns just the physical removal (the retry path
    for an incomplete run). Ids are matched against live rows first, so retrying with an id
    that has since been re-created (an imported or restored row with the same id) forgets
    that new row instead: check the preview before adding --yes.

    User-run through the CLI only: never an MCP tool, and the command guard denies the
    model's ``forget --yes``.
    """
    require_text(target, "target")
    with closing(engine.connect(project_id)) as db:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN" if dry_run else "BEGIN IMMEDIATE")
        try:
            plan = _forget_plan(db, target.strip())
            result: dict[str, Any] = {
                "target": plan["target"],
                "people": len(plan["people"]),
                "records": len(plan["records"]),
                "entities": len(plan["entities"]),
                "relations": len(plan["relations"]),
                "events": len(plan["events"]),
                "updated_records": len(plan["updates"]),
                "dry_run": dry_run,
                "details": plan["details"],
            }
            again = plan["target"] == "already forgotten"
            if again:
                result["physical_removal_only"] = True
            elif not dry_run:
                _forget_apply(db, plan)
                db.commit()
        finally:
            if db.in_transaction:
                db.rollback()
    if dry_run:
        return result
    result.update(_physically_remove(engine, project_id))
    if not result["physical_removal_complete"]:
        # Any id this run logged finds the store "already forgotten": a retry runs only the
        # physical removal. Name one the user can paste.
        retry = target.strip() if again else min(plan["records"] | plan["entities"])
        result["retry"] = f"project-context forget {project_id} {retry} --yes"
    return result


PROFILE_BYTES = 2048
PROFILE_FACT_CHARS = 300
# True would load confirmed personal-space profile facts in company sessions too; False keeps
# every space's profile to its own projects. 2026-12-10 user decision: "Personal only", the
# walls apply both ways with no exception.
PROFILE_CROSSES_SPACES = False
PROFILE_SQL = (
    f"SELECT body,valid_from FROM records WHERE status='confirmed' AND {CURRENT} "
    "AND (subject_key LIKE 'profile:%' OR json_extract(metadata,'$.tags') LIKE '%\"profile\"%')"
)


def profile_text(engine: Any, project_id: str) -> str:
    """Confirmed profile facts (subject profile:* or tag profile), at most 2 KB (spec §5.7).

    Sources are the projects in `project_id`'s space only (plus personal-space projects if
    PROFILE_CROSSES_SPACES were True), so no fact crosses a wall in either direction. A
    project in a sealed (walled) space has no profile.
    engine.project_root applies the engine's own scope, so a project outside it is
    "Unknown project ID" here too. Stores are opened read-only and never migrated: one that
    is not at the current schema version is skipped.
    """
    from . import spaces
    from .identity import Identity
    from .retrieval import sealed, space_projects

    active = spaces.space_for_path(engine.project_root(project_id))
    if sealed(active):
        return ""
    everything = Identity.projects(engine)
    sources = space_projects(engine, active, everything)
    if PROFILE_CROSSES_SPACES:
        sources |= space_projects(engine, spaces.personal_space(), everything)
    facts: list[dict[str, Any]] = []
    for project in everything:
        root = Path(project["root"])
        if project["project_id"] not in sources or not root.is_dir():
            continue
        # The one deliberate cross-space read: engine.connect is walled to the active space.
        try:
            with closing(connect_read_only(root, current_only=True)) as db:
                facts += [dict(row) for row in db.execute(PROFILE_SQL)]
        except (OSError, ValueError, sqlite3.Error):
            continue
    facts.sort(key=lambda fact: fact["valid_from"] or "", reverse=True)
    lines = ["Profile (confirmed):"]
    seen: set[str] = set()
    for fact in facts:
        text = " ".join(fact["body"].split())[:PROFILE_FACT_CHARS]
        key = dedupe.normalise(text)
        if key in seen:
            continue
        seen.add(key)
        if len("\n".join([*lines, "- " + text]).encode()) > PROFILE_BYTES:
            break
        lines.append("- " + text)
    return "\n".join(lines) if len(lines) > 1 else ""


# One profile file per space, under spaces.state_dir(): a single shared profile.md (as the
# spec and plan first said) would mix company and personal facts. Import this or
# profile_path rather than spelling the name again.
PROFILE_FILE = "profiles/{space}.md"
SEALED_PROFILE_ID = "_sealed"  # every walled space (no valid space id starts with "_")


def profile_path(space: Any) -> Path:
    """~/.project-context/profiles/<space id>.md; one shared empty file for walled spaces."""
    from . import spaces
    from .retrieval import sealed

    name = SEALED_PROFILE_ID if sealed(space) else space.id
    return spaces.state_dir() / PROFILE_FILE.format(space=name)


def write_profile(engine: Any, project_id: str) -> Path:
    """Write profile_text to profile_path of `project_id`'s space (0600); the file is empty
    when there are no confirmed profile facts."""
    from . import spaces

    path = profile_path(spaces.space_for_path(engine.project_root(project_id)))
    path.parent.mkdir(mode=0o700, exist_ok=True)
    text = profile_text(engine, project_id)
    temp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")  # concurrent writers
    temp.touch(mode=0o600)
    temp.write_text(text + "\n" if text else "")
    temp.replace(path)
    return path
