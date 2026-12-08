"""Injection-safe keyword search and conservative bounded evidence packets."""

import json
import math
import re
from typing import Any

from .models import PROMPT_SOURCE_PREFIX


def budget_packet(
    rows: list[dict[str, Any]], budget_tokens: int, *, compact: bool = True
) -> dict[str, Any]:
    if not isinstance(budget_tokens, int) or not 0 <= budget_tokens <= 32000:
        raise ValueError("budget_tokens must be between 0 and 32000")
    evidence: list[dict[str, Any]] = []
    # One UTF-8 byte per estimated token is deliberately conservative, including metadata.
    for row in rows:
        compact_keys = {
            "event_id",
            "source",
            "source_id",
            "session_id",
            "role",
            "body",
            "revision",
            "source_status",
            "redacted",
            "branch",
            "records",
            "truncated",
            "original_chars",
        }
        candidate = {
            key: value
            for key, value in row.items()
            if (not compact or key in compact_keys) and value is not None
        }
        if compact:
            candidate["branch"] = row.get("branch")
            candidate["timestamp"] = row.get("event_time") or row.get("captured_at")
        body = candidate.pop("body")
        candidate["body"] = ""
        overhead = len(json.dumps(evidence + [candidate], ensure_ascii=False).encode())
        remaining = budget_tokens - overhead
        if remaining <= 0:
            continue
        encoded = body.encode()[:remaining]
        candidate["body"] = encoded.decode("utf-8", errors="ignore")
        candidate["truncated"] = bool(candidate.get("truncated")) or len(encoded) < len(
            body.encode()
        )
        if len(json.dumps(evidence + [candidate], ensure_ascii=False).encode()) > budget_tokens:
            candidate["body"] = candidate["body"][:-30]
        if len(json.dumps(evidence + [candidate], ensure_ascii=False).encode()) <= budget_tokens:
            evidence.append(candidate)
    count = len(json.dumps(evidence, ensure_ascii=False).encode()) if evidence else 0
    return {
        "status": "ok" if evidence else ("budget_exhausted" if rows else "no_hits"),
        "evidence": evidence,
        "token_count": count,
        "budget_tokens": budget_tokens,
        "token_estimator": "utf8-bytes-conservative",
    }


STOP_WORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "is",
        "are",
        "was",
        "were",
        "what",
        "which",
        "where",
        "when",
        "how",
        "why",
        "do",
        "does",
        "did",
        "can",
        "could",
        "would",
        "should",
        "please",
        "me",
        "my",
        "we",
        "you",
        "your",
        "for",
        "to",
        "of",
        "in",
        "on",
        "from",
        "and",
        "or",
        "it",
        "that",
        "this",
        "with",
        "about",
        "there",
        "be",
        "been",
        "as",
        "at",
        "our",
        "i",
        "have",
        "has",
    ]
)


def search_context(
    engine: Any,
    project_id: str,
    query: str,
    filters: dict[str, Any] | None = None,
    budget_tokens: int = 2000,
) -> dict[str, Any]:
    filters = filters or {}
    allowed = {
        "branch",
        "source",
        "session_id",
        "role",
        "exclude_event_ids",
        "include_history",
        "event_ids",
        "exclude_user_body",
    }
    if set(filters) - allowed:
        raise ValueError("Unknown search filter")
    tokens = [
        token
        for token in dict.fromkeys(re.findall(r"\w+", query.lower(), flags=re.UNICODE))
        if token not in STOP_WORDS
    ][:40]
    with engine.connect(project_id) as db:
        db.execute("BEGIN")
        revision = int(db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0])
        if not tokens:
            return dict(budget_packet([], budget_tokens), project_revision=revision)
        expression = " OR ".join('"' + t.replace('"', '""') + '"' for t in tokens)
        record_clauses = ["(title LIKE ? OR body LIKE ?)" for _ in tokens]
        record_params = ["%" + token + "%" for token in tokens for _ in range(2)]
        status_clause = (
            ""
            if filters.get("include_history")
            else " AND status NOT IN ('superseded','retracted')"
        )
        records = [
            dict(row)
            for row in db.execute(
                "SELECT * FROM records WHERE ("
                + " OR ".join(record_clauses)
                + ")"
                + status_clause
                + " LIMIT 50",
                record_params,
            )
        ]
        linked: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            for event_id in json.loads(record["source_event_ids"]):
                linked.setdefault(event_id, []).append(
                    {key: record[key] for key in ("record_id", "kind", "title", "status")}
                )
        clauses = [
            "(e.event_id IN (SELECT event_id FROM events_fts WHERE events_fts MATCH ?)"
            + (" OR e.event_id IN (" + ",".join("?" for _ in linked) + ")" if linked else "")
            + ")"
        ]
        params: list[Any] = [expression, *linked]
        for key in ("source", "session_id", "role"):
            if key in filters:
                clauses.append(f"e.{key}=?")
                params.append(filters[key])
        if "exclude_user_body" in filters:
            clauses.append("(e.role!='user' OR e.body!=?)")
            params.append(filters["exclude_user_body"])
        if "branch" in filters:
            clauses.append("(e.branch=? OR e.branch IS NULL)")
            params.append(filters["branch"])
        if "event_ids" in filters:
            ids = filters["event_ids"]
            if not ids:
                return dict(budget_packet([], budget_tokens), project_revision=revision)
            clauses.append("e.event_id IN (" + ",".join("?" for _ in ids) + ")")
            params.extend(ids)
        for event_id in filters.get("exclude_event_ids", []):
            clauses.append("e.event_id!=?")
            params.append(event_id)
        if not filters.get("include_history"):
            clauses.append(
                "NOT EXISTS (SELECT 1 FROM events newer WHERE newer.source=e.source AND newer.session_id=e.session_id AND newer.source_id=e.source_id AND newer.revision>e.revision)"
            )
        rows = db.execute(
            "SELECT e.* FROM events e WHERE "
            + " AND ".join(clauses)
            + " ORDER BY e.captured_at DESC LIMIT 500",
            params,
        ).fetchall()
        scores = {}
        snippets = {}
        if rows:
            ids = [row["event_id"] for row in rows]
            ranked = list(
                db.execute(
                    "SELECT event_id,bm25(events_fts),snippet(events_fts,1,'','',' … ',64) FROM events_fts WHERE events_fts MATCH ? "
                    "AND event_id IN (" + ",".join("?" for _ in ids) + ")",
                    [expression, *ids],
                )
            )
            scores = {row[0]: row[1] for row in ranked}
            snippets = {row[0]: row[2] for row in ranked}
    evidence = [dict(row) for row in rows]
    for row in evidence:
        if row["event_id"] in linked:
            row["records"] = sorted(
                linked[row["event_id"]],
                key=lambda r: (
                    r["status"] != "confirmed",
                    -sum(token in r["title"].lower() for token in tokens),
                ),
            )[:2]
            for record in row["records"]:
                record["title"] = record["title"][:96]
    evidence.sort(
        key=lambda row: (
            not bool(row.get("records")),
            bool(row["source_id"].startswith(PROMPT_SOURCE_PREFIX))
            or (row["role"] == "user" and row["body"].rstrip().endswith("?")),
            scores.get(row["event_id"], 0) / math.sqrt(max(1, len(row["body"].split()))),
            len(row["body"].encode()),
        )
    )
    for row in evidence:
        if len(row["body"]) > 700:
            row["original_chars"] = len(row["body"])
            row["body"] = snippets.get(row["event_id"], row["body"][:700])
            row["truncated"] = True
    return dict(budget_packet(evidence, budget_tokens), project_revision=revision)


def fetch_evidence(
    engine: Any, project_id: str, event_ids: list[str], budget_tokens: int = 2000
) -> dict[str, Any]:
    if len(event_ids) > 100:
        raise ValueError("Fetch at most 100 evidence IDs")
    with engine.connect(project_id) as db:
        rows = [
            dict(row)
            for event_id in dict.fromkeys(event_ids)
            if (row := db.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone())
        ]
    return budget_packet(rows, budget_tokens, compact=False)


def read_only_search(
    engine: Any, project_id: str, query: str, budget_tokens: int = 2000
) -> dict[str, Any]:
    """Search an existing store without writable initialization or fake audit claims.

    Missing/corrupt/unreadable stores raise their actual error. The host must report
    unavailable context if this independent read path also fails. SQLite mode=ro
    never creates a missing database; its normal WAL reader semantics are retained.
    """
    import sqlite3
    from contextlib import contextmanager

    from .ingest import redact

    path = engine.project_root(project_id) / ".project-memory/memory.sqlite"
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Project memory storage cannot be a symlink")

    class Reader:
        @contextmanager
        def connect(self, selected_project: str):
            if selected_project != project_id:
                raise ValueError("Read-only fallback project mismatch")
            database = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
            database.row_factory = sqlite3.Row
            try:
                yield database
            finally:
                database.close()

    packet = search_context(
        Reader(), project_id, query, {"exclude_user_body": redact(query)}, budget_tokens
    )
    packet["retrieval_status"] = packet["status"]
    packet["status"] = "degraded"
    packet["mode"] = "read_only"
    packet["audit_persisted"] = False
    return packet
