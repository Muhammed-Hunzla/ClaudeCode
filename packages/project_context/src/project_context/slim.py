"""Shrink an existing store: old tool events to summaries, injected context out of search.

User-run through `project-context slim <project> [--yes]`. Without --yes it only counts.
With --yes it takes a snapshot first (operations.backup) and refuses if that fails, then, in
one write transaction, rewrites oversized PostToolUse tool bodies to the summary new captures
store (ingest.tool_summary) and drops injected context (models.is_injected_context) from the
events search index; VACUUM and WAL truncation follow. Event ids, revisions, content hashes,
metadata and every record's evidence ids are unchanged. A second run finds nothing to do.
"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import Any

from .ingest import CHANGED_FILES_START, TOOL_SUMMARY_START, UNKNOWN_PATHS, tool_summary
from .models import apply_command, is_injected_context
from .storage import increment_revision

# Busy wait before refusing: slim never queues behind a live session's writer.
BUSY_MS = 100
# Leading characters of an indexed body read to recognise injected context.
PREFIX_PROBE = 200


class StoreBusy(RuntimeError):
    """Another connection holds the store's write lock."""


def store_bytes(engine: Any, project_id: str) -> int:
    """Bytes of the store files (database, WAL, shared memory); shared with retire."""
    memory = engine.project_root(project_id) / ".project-memory"
    names = ("memory.sqlite", "memory.sqlite-wal", "memory.sqlite-shm")
    return sum(path.stat().st_size for name in names if (path := memory / name).is_file())


def _slimmed(body: str, metadata: str) -> str | None:
    """The summary for one stored tool body; None when it is one already or would not shrink."""
    if body.startswith((TOOL_SUMMARY_START, CHANGED_FILES_START)):
        return None
    try:
        nested = json.loads(metadata).get("metadata") or {}
    except (ValueError, AttributeError):
        nested = {}
    name = nested.get("tool_name") if isinstance(nested, dict) else None
    try:
        response: Any = json.loads(body)  # older captures stored json.dumps(tool_response)
    except ValueError:
        response = body
    summary = tool_summary(name, {}, response)
    if summary == CHANGED_FILES_START + UNKNOWN_PATHS:
        # A write row whose stored response names no path: the summary would replace the old
        # body's file list with "unknown", so the row is left as it is.
        return None
    return summary if len(summary.encode()) < len(body.encode()) else None


def _plan(db: sqlite3.Connection) -> dict[str, Any]:
    rewrites: dict[str, str] = {}
    before = after = 0
    for event_id, body, metadata in db.execute(
        "SELECT event_id,body,metadata FROM events WHERE role='tool' AND quarantined=0 "
        "AND json_extract(metadata,'$.metadata.hook_event')='PostToolUse'"
    ):
        summary = _slimmed(body, metadata)
        if summary is not None:
            rewrites[event_id] = summary
            before += len(body.encode())
            after += len(summary.encode())
    injected = [
        event_id
        for event_id, head in db.execute(
            "SELECT event_id,substr(LTRIM(body,char(32,9,10,11,12,13)),1,?) FROM events "
            "WHERE event_id IN (SELECT event_id FROM events_fts)",
            (PREFIX_PROBE,),
        )
        if is_injected_context(head)
    ]
    return {
        "rewrites": rewrites,
        "injected": injected,
        "tool_body_bytes_before": before,
        "tool_body_bytes_after": after,
    }


@contextmanager
def _refuse_if_busy() -> Iterator[None]:
    """Turn SQLite's locked/busy error into StoreBusy; every other error passes through."""
    try:
        yield
    except sqlite3.OperationalError as exc:
        if any(word in str(exc).lower() for word in ("locked", "busy")):
            raise StoreBusy(
                "Another session is writing to this store; the command changed nothing. "
                "Retry when no assistant session is active."
            ) from exc
        raise


def connect_unless_busy(engine: Any, project_id: str) -> sqlite3.Connection:
    """The writable store connection, or StoreBusy; shared with retire."""
    with _refuse_if_busy():  # storage.connect takes the write lock briefly on every open
        return engine.connect(project_id)


def _counts(plan: dict[str, Any]) -> dict[str, int]:
    return {
        "tool_events": len(plan["rewrites"]),
        "tool_body_bytes_before": plan["tool_body_bytes_before"],
        "tool_body_bytes_after": plan["tool_body_bytes_after"],
        "injected_unindexed": len(plan["injected"]),
    }


def begin_write(db: sqlite3.Connection) -> None:
    """Take the write lock within BUSY_MS, or StoreBusy; shared with retire."""
    db.execute(f"PRAGMA busy_timeout={BUSY_MS}")
    with _refuse_if_busy():
        db.execute("BEGIN IMMEDIATE")


def _apply(db: sqlite3.Connection, plan: dict[str, Any]) -> None:
    for event_id, summary in plan["rewrites"].items():
        db.execute("UPDATE events SET body=? WHERE event_id=?", (summary, event_id))
        db.execute("DELETE FROM events_fts WHERE event_id=?", (event_id,))
        db.execute("INSERT INTO events_fts(event_id,body) VALUES(?,?)", (event_id, summary))
    db.executemany("DELETE FROM events_fts WHERE event_id=?", [(i,) for i in plan["injected"]])
    if plan["rewrites"] or plan["injected"]:
        db.execute("INSERT INTO events_fts(events_fts) VALUES('optimize')")
        increment_revision(db)


def slim(engine: Any, project_id: str, dry_run: bool = True) -> dict[str, Any]:
    """Count (dry run) or apply the store slimming; see the module docstring."""
    from .knowledge import truncate_wal
    from .operations import backup

    result: dict[str, Any] = {"project_id": project_id, "dry_run": dry_run}
    result["file_bytes_before"] = store_bytes(engine, project_id)
    with closing(connect_unless_busy(engine, project_id)) as db:
        # The preview reads one snapshot; --yes probes the write lock first, so a busy store
        # is refused before a backup is taken.
        if dry_run:
            db.execute("BEGIN")
        else:
            begin_write(db)
        try:
            plan = _plan(db)
        finally:
            db.rollback()
    result.update(_counts(plan))
    result["nothing_to_do"] = not (plan["rewrites"] or plan["injected"])
    if dry_run or result["nothing_to_do"]:
        return result
    try:
        result["backup"] = backup(engine, project_id)["path"]
    except Exception as exc:
        raise RuntimeError(
            f"Backup before slim failed ({type(exc).__name__}); slim changed nothing."
        ) from exc
    with closing(connect_unless_busy(engine, project_id)) as db:
        begin_write(db)
        try:
            plan = _plan(db)  # Re-read under the write lock: the store may have changed.
            _apply(db, plan)
            db.commit()
        finally:
            if db.in_transaction:
                db.rollback()
        result.update(_counts(plan))
        try:
            db.execute("VACUUM")
            result["vacuumed"] = True
        except sqlite3.Error as exc:
            result["vacuumed"] = False
            result["vacuum_error"] = f"{type(exc).__name__}: {exc}"
        result["wal_truncated"] = truncate_wal(db)
    result["file_bytes_after"] = store_bytes(engine, project_id)
    return result


def report(project_id: str, result: dict[str, Any], any_space: bool = False) -> str:
    """One readable line for the person running slim (stdout stays JSON)."""
    if result.get("nothing_to_do"):
        return "Nothing to slim: tool events are summaries and injected context is unindexed."
    change = (
        f"{result['tool_events']} tool events "
        f"({result['tool_body_bytes_before']} -> {result['tool_body_bytes_after']} body bytes) "
        f"and {result['injected_unindexed']} injected-context events out of search"
    )
    if result["dry_run"]:
        return (
            f"Preview (nothing changed): slim would shrink {change}. "
            "To apply (a backup is taken first), run: "
            + apply_command("slim", project_id, any_space=any_space)
        )
    return (
        f"Slimmed {change}. Store {result['file_bytes_before']} -> "
        f"{result['file_bytes_after']} bytes; backup snapshot: {result['backup']}"
    )
