"""Explicitly enabled, evidence-bound provider processing with durable cost reservations."""

import hashlib
import json
from typing import Any, Protocol

from .models import json_text, utc_now


class ExtractionProvider(Protocol):
    name: str

    def extract(self, evidence: list[dict[str, Any]]) -> dict[str, Any]: ...


def configure_processing(
    engine: Any,
    project_id: str,
    *,
    enabled: bool = False,
    provider: str | None = None,
    budget_microunits: int = 0,
    max_batch_cost_microunits: int = 0,
) -> dict[str, Any]:
    if any(type(v) is not int or v < 0 for v in (budget_microunits, max_batch_cost_microunits)):
        raise ValueError("Processing budgets must be nonnegative integer microunits")
    if enabled and (not provider or not max_batch_cost_microunits):
        raise ValueError("Explicit provider and positive per-batch budget required")
    policy = {
        "enabled": enabled,
        "provider": provider,
        "budget_microunits": budget_microunits,
        "max_batch_cost_microunits": max_batch_cost_microunits,
    }
    with engine.connect(project_id) as db:
        db.execute(
            "INSERT INTO metadata(key,value) VALUES('processing_policy',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json_text(policy),),
        )
    return policy


def process_pending(
    engine: Any,
    project_id: str,
    provider: ExtractionProvider | None = None,
    batch_size: int = 20,
    budget_tokens: int = 8000,
) -> dict[str, Any]:
    if not 1 <= batch_size <= 100:
        raise ValueError("batch_size must be between 1 and 100")
    with engine.connect(project_id) as db:
        row = db.execute("SELECT value FROM metadata WHERE key='processing_policy'").fetchone()
        policy = json.loads(row[0]) if row else {"enabled": False}
        if not policy["enabled"]:
            return {"status": "disabled", "provider_calls": 0}
        if provider is None or provider.name != policy["provider"]:
            raise ValueError("Explicit configured provider implementation required")
        db.execute(
            "CREATE TABLE IF NOT EXISTS processing_runs(run_id TEXT PRIMARY KEY,provider TEXT,event_ids TEXT,status TEXT,reserved_microunits INTEGER,cost_microunits INTEGER,created_at TEXT,error TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS processed_events(event_id TEXT,provider TEXT,run_id TEXT,PRIMARY KEY(event_id,provider))"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS processing_skips(event_id TEXT,provider TEXT,reason TEXT,created_at TEXT,PRIMARY KEY(event_id,provider))"
        )
        events = [
            dict(row)
            for row in db.execute(
                "SELECT event_id FROM events WHERE quarantined=0 "
                "AND event_id NOT IN (SELECT event_id FROM processed_events WHERE provider=?) "
                "AND event_id NOT IN (SELECT event_id FROM processing_skips WHERE provider=?) ORDER BY captured_at LIMIT ?",
                (provider.name, provider.name, batch_size),
            )
        ]
    if not events:
        return {"status": "no_pending", "provider_calls": 0}
    packet = engine.fetch_evidence(project_id, [r["event_id"] for r in events], budget_tokens)
    # Only complete evidence is sent and later marked processed. Events that did not fit
    # wait for the next batch; the first pending event not fitting alone never will.
    evidence = [item for item in packet["evidence"] if not item.get("truncated")]
    if events[0]["event_id"] not in {item["event_id"] for item in evidence}:
        with engine.connect(project_id) as db:
            db.execute(
                "INSERT OR IGNORE INTO processing_skips VALUES(?,?,'exceeds_budget',?)",
                (events[0]["event_id"], provider.name, utc_now()),
            )
        return {
            "status": "insufficient_budget",
            "provider_calls": 0,
            "skipped_event_ids": [events[0]["event_id"]],
        }
    ids = [r["event_id"] for r in evidence]
    run_id = hashlib.sha256(json_text([provider.name, ids]).encode()).hexdigest()
    reservation = policy["max_batch_cost_microunits"]
    with engine.connect(project_id) as db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute(
            "SELECT status FROM processing_runs WHERE run_id=?", (run_id,)
        ).fetchone()
        if prior:
            return {
                "status": "already_processed"
                if prior[0] == "complete"
                else "retry_requires_review",
                "provider_calls": 0,
                "run_id": run_id,
            }
        spent = db.execute(
            "SELECT COALESCE(SUM(COALESCE(cost_microunits,reserved_microunits)),0) FROM processing_runs"
        ).fetchone()[0]
        if spent + reservation > policy["budget_microunits"]:
            return {"status": "budget_exhausted", "provider_calls": 0}
        db.execute(
            "INSERT INTO processing_runs VALUES(?,?,?,'reserved',?,NULL,?,NULL)",
            (run_id, provider.name, json_text(ids), reservation, utc_now()),
        )
    try:
        result = provider.extract(evidence)
        records = result.get("records", [])
        cost = result.get("cost_microunits")
        if (
            type(cost) is not int
            or not 0 <= cost <= reservation
            or not isinstance(records, list)
            or len(records) > 100
        ):
            raise ValueError("Invalid provider cost or record batch")
        for record in records:
            refs = record.get("source_event_ids", [])
            if (
                not refs
                or not set(refs) <= set(ids)
                or record.get("kind")
                not in {"requirement", "decision", "finding", "task", "issue", "outcome", "summary"}
                or not isinstance(record.get("title"), str)
                or not record["title"].strip()
            ):
                raise ValueError("Provider supplied unsupported or unbound record")
        created = []
        for record in records:
            created.append(
                engine.record_record(
                    project_id,
                    record["kind"],
                    record["title"],
                    record["source_event_ids"],
                    "proposed",
                    metadata={"processing_run": run_id, "provider": provider.name},
                )["record_id"]
            )
        with engine.connect(project_id) as db:
            db.execute(
                "UPDATE processing_runs SET status='complete',cost_microunits=? WHERE run_id=?",
                (cost, run_id),
            )
            db.executemany(
                "INSERT OR IGNORE INTO processed_events VALUES(?,?,?)",
                [(event_id, provider.name, run_id) for event_id in ids],
            )
        return {
            "status": "complete",
            "provider_calls": 1,
            "run_id": run_id,
            "record_ids": created,
            "cost_microunits": cost,
        }
    except (ValueError, TypeError, KeyError, OSError, TimeoutError) as exc:
        with engine.connect(project_id) as db:
            db.execute(
                "UPDATE processing_runs SET status='rejected',error=? WHERE run_id=?",
                (type(exc).__name__, run_id),
            )
        return {
            "status": "rejected",
            "provider_calls": 1,
            "run_id": run_id,
            "error": type(exc).__name__,
        }
