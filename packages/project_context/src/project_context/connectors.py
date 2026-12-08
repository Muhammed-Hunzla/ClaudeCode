"""Selected-scope source protocol; no speculative live platform APIs."""

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from .models import json_text, utc_now
from .storage import increment_revision


@dataclass(frozen=True)
class SourcePage:
    events: list[dict[str, Any]]
    next_cursor: str | None
    done: bool = False
    source_status: str = "connected"


class SourceAdapter(Protocol):
    name: str

    def fetch_page(self, cursor: str | None, scopes: list[str]) -> SourcePage: ...


def sync_source(
    engine: Any,
    project_id: str,
    adapter: SourceAdapter,
    selected_scopes: list[str],
    max_pages: int = 10,
) -> dict[str, Any]:
    if not selected_scopes or not all(isinstance(s, str) and s for s in selected_scopes):
        raise ValueError("Explicit selected source scopes required")
    if not 1 <= max_pages <= 100:
        raise ValueError("max_pages must be between 1 and 100")
    scopes = sorted(set(selected_scopes))
    binding = hashlib.sha256(json_text([adapter.name, scopes]).encode()).hexdigest()
    job_id = "sync:" + binding
    with engine.connect(project_id) as db:
        db.execute(
            "INSERT OR IGNORE INTO source_bindings(binding_id,source,scope,policy) VALUES(?,?,?,?)",
            (binding, adapter.name, json_text(scopes), json_text({"retain_local": True})),
        )
        db.execute(
            "INSERT OR IGNORE INTO sync_state(source_id,status) VALUES(?,'pending')", (binding,)
        )
        db.execute(
            "INSERT OR IGNORE INTO jobs(job_id,kind,payload,status,idempotency_key) VALUES(?,'source_sync',?,'pending',?)",
            (job_id, json_text({"binding_id": binding}), job_id),
        )
        state = db.execute("SELECT * FROM sync_state WHERE source_id=?", (binding,)).fetchone()
        cursor = state["cursor"]
    captured = 0
    try:
        for _ in range(max_pages):
            page = adapter.fetch_page(cursor, scopes)
            if not isinstance(page, SourcePage) or len(page.events) > 1000:
                raise ValueError("Invalid or oversized source page")
            for event in page.events:
                if event.get("scope") not in scopes:
                    continue
                if event.get("deleted"):
                    with engine.connect(project_id) as db:
                        db.execute(
                            "UPDATE events SET source_status='deleted_remotely' WHERE source=? AND source_id=? AND session_id=?",
                            (
                                adapter.name,
                                event.get("source_id"),
                                str(event.get("session_id", "local")),
                            ),
                        )
                        increment_revision(db)
                    continue
                receipt = engine.record_event(project_id, dict(event, source=adapter.name))
                captured += int(receipt["inserted"])
            # Every event is durable before advancing the checkpoint. A crash replays safely.
            with engine.connect(project_id) as db:
                db.execute(
                    "UPDATE sync_state SET cursor=?,last_success=?,error=NULL,status=? WHERE source_id=?",
                    (
                        page.next_cursor,
                        utc_now(),
                        "complete" if page.done else page.source_status,
                        binding,
                    ),
                )
                db.execute(
                    "UPDATE jobs SET status=?,next_retry=NULL WHERE job_id=?",
                    ("complete" if page.done else "pending", job_id),
                )
            if not page.done and page.next_cursor == cursor:
                raise ValueError("Source cursor did not advance")
            cursor = page.next_cursor
            if page.done:
                return {
                    "status": "complete",
                    "cursor": cursor,
                    "captured": captured,
                    "binding_id": binding,
                }
    except (OSError, ValueError, TimeoutError) as exc:
        with engine.connect(project_id) as db:
            # Log exception class only; upstream messages may contain credentials or source content.
            db.execute(
                "UPDATE sync_state SET error=?,status='retry_pending' WHERE source_id=?",
                (type(exc).__name__, binding),
            )
            db.execute(
                "UPDATE jobs SET status='retry_pending',attempts=attempts+1,next_retry=? WHERE job_id=?",
                ((datetime.now(UTC) + timedelta(seconds=30)).isoformat(), job_id),
            )
        return {
            "status": "retry_pending",
            "cursor": cursor,
            "captured": captured,
            "binding_id": binding,
            "error": type(exc).__name__,
        }
    return {"status": "pending", "cursor": cursor, "captured": captured, "binding_id": binding}
