"""Coalesced deterministic map job drained at completed-turn boundaries."""

import json
import sqlite3
import subprocess
from typing import Any

from .models import utc_now


def maintain_context(engine: Any, project_id: str) -> dict[str, Any]:
    from .context_graph import refresh_context_graph

    state = engine.get_project_status(project_id)
    root = engine.project_root(project_id) / ".project-memory/context"
    revision = str(state["revision"])
    try:
        graph = json.loads((root / ".ua/knowledge-graph.json").read_text())
        if str(graph["contextProvenance"]["revision"]) == revision:
            return {"status": "current", "revision": revision}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    job = "context-graph"
    with engine.connect(project_id) as db:
        db.execute(
            "INSERT INTO jobs(job_id,kind,payload,status,idempotency_key) VALUES(?,'context_graph',?,'pending',?) ON CONFLICT(job_id) DO UPDATE SET payload=excluded.payload,status='pending'",
            (job, json.dumps({"revision": revision}), job),
        )
    try:
        receipt = refresh_context_graph(engine, project_id)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        with engine.connect(project_id) as db:
            db.execute(
                "UPDATE jobs SET attempts=attempts+1,payload=?,status='pending' WHERE job_id=?",
                (
                    json.dumps(
                        {
                            "revision": revision,
                            "error": type(exc).__name__,
                            "last_attempt": utc_now(),
                        }
                    ),
                    job,
                ),
            )
        return {"status": "pending", "error": type(exc).__name__, "evidence_available": True}
    with engine.connect(project_id) as db:
        db.execute(
            "UPDATE jobs SET payload=?,status='complete',next_retry=NULL WHERE job_id=?",
            (json.dumps(receipt), job),
        )
    return dict(receipt, status="complete")
