"""Replay recent memory batches on a COPY of a project store: bytes the assistant receives.

Usage: python tools/measure_memory_cost.py COPY_OF_memory.sqlite [BATCHES]
Read-only on the copy; never point it at a live store. Before = chunks + the indented schema
every batch (what MCP clients displayed). After = chunks + link candidates and hint + the
compact schema once per session (schema_ref afterwards).
"""

import json
import sqlite3
import sys

from project_context import extraction, retrieval


def main(path: str, count: int = 60) -> dict:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    batches = db.execute(
        "SELECT batch_id,client,session_id FROM extraction_batches WHERE status='completed' "
        "ORDER BY rowid DESC LIMIT ?",
        (count,),
    ).fetchall()[::-1]
    old_schema = len(json.dumps(extraction.SUBMISSION_SCHEMA, indent=2).encode())
    seen: set[tuple[str, str]] = set()
    before = after = candidates_total = with_candidates = 0
    for batch in batches:
        bodies = [
            r["body"]
            for r in db.execute(
                "SELECT body FROM extraction_chunks WHERE batch_id=?", (batch["batch_id"],)
            )
        ]
        chunks = sum(len(b.encode()) for b in bodies)
        offered = extraction._link_candidates(db, bodies)
        extra = (
            len(
                json.dumps({"link_candidates": offered, "link_hint": extraction.LINK_HINT}).encode()
            )
            if offered
            else 0
        )
        key = (batch["client"], batch["session_id"])
        schema = (
            len(extraction.SCHEMA_TEXT.encode()) if key not in seen else len(extraction.SCHEMA_REF)
        )
        seen.add(key)
        before += chunks + old_schema
        after += chunks + extra + schema
        candidates_total += len(offered)
        with_candidates += bool(offered)
    n = len(batches) or 1
    return {
        "batches": len(batches),
        "sessions": len(seen),
        "avg_bytes_before": before // n,
        "avg_bytes_after": after // n,
        "saving_percent": round(100 * (before - after) / before, 1) if before else 0.0,
        "batches_with_candidates": with_candidates,
        "avg_candidates": round(candidates_total / n, 2),
        "old_schema_bytes": old_schema,
        "new_schema_bytes": len(extraction.SCHEMA_TEXT.encode()),
    }


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 60), indent=2))
    assert retrieval  # the ranking used is retrieval.ranked_records via extraction
