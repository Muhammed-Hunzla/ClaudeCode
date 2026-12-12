import concurrent.futures

import pytest

from project_context.engine import Engine
from project_context.extraction import claim_extraction, complete_extraction, extraction_status


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    e = Engine(tmp_path / "registry")
    p = e.register(root)["project_id"]
    e.record_event(
        p,
        {
            "source": "codex",
            "source_id": "one",
            "session_id": "s",
            "role": "user",
            "body": "Use SQLite.",
        },
    )
    return e, p


def finish(e, p, b, **kw):
    payload = {
        "records": [],
        "entities": [],
        "relations": [],
        "reviewed_chunk_ids": [c["chunk_id"] for c in b["chunks"]],
    }
    payload.update(kw)
    return complete_extraction(e, p, "codex", "s", b["batch_id"], b["lease_token"], **payload)


def test_no_fact_restart_retry(setup):
    e, p = setup
    b = claim_extraction(e, p, "codex", "s")
    assert extraction_status(e, p)["pending_chunks"] == 1
    e = Engine(e.registry_dir)
    receipt = finish(e, p, b)
    assert finish(e, p, b) == receipt
    assert extraction_status(e, p)["completed_chunks"] == 1
    assert not claim_extraction(e, p, "codex", "s")["chunks"]
    with pytest.raises(ValueError):
        finish(e, p, b, records=[{}])


def test_leases_and_expiry(setup):
    e, p = setup
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        batches = list(pool.map(lambda s: claim_extraction(e, p, "codex", s), ["s", "other"]))
    assert sorted(len(b["chunks"]) for b in batches) == [0, 1]
    b = next(b for b in batches if b["chunks"])
    with e.connect(p) as db:
        db.execute("UPDATE extraction_batches SET expires_at=0")
    fresh = claim_extraction(e, p, "codex", "s")
    assert fresh["chunks"] == b["chunks"]
    with pytest.raises(ValueError):
        finish(e, p, b)
    finish(e, p, fresh)


def test_chunk_bounds_and_revisions(setup):
    e, p = setup
    e.record_event(
        p,
        {
            "source": "codex",
            "source_id": "long",
            "session_id": "s",
            "role": "user",
            "body": "🙂" * 12000,
        },
    )
    b = claim_extraction(e, p, "codex", "s")
    assert sum(len(c["body"].encode()) for c in b["chunks"]) <= 16384
    assert all(len(c["body"].encode()) <= 4096 for c in b["chunks"])
    assert extraction_status(e, p)["pending_chunks"] > len(b["chunks"])
    assert all(c["revision"] == 1 for c in b["chunks"])


def test_atomic_provenance_ownership_and_confirmation(setup):
    e, p = setup
    b = claim_extraction(e, p, "codex", "s")
    c = b["chunks"][0]["chunk_id"]
    record = {
        "kind": "decision",
        "title": "SQLite",
        "body": "Use SQLite.",
        "status": "confirmed",
        "evidence": [{"chunk_id": c, "quote": "Use SQLite."}],
    }
    with pytest.raises(ValueError):
        complete_extraction(
            e, p, "claude-code", "s", b["batch_id"], b["lease_token"], [], [], [], [c]
        )
    with pytest.raises(ValueError):
        finish(e, p, b, records=[record, dict(record, kind="invalid")])
    with e.connect(p) as db:
        assert db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 0
    with pytest.raises(ValueError):
        finish(e, p, b, records=[dict(record, evidence=[{"chunk_id": c, "quote": "invented"}])])
    with pytest.raises(ValueError):
        finish(e, p, b, reviewed_chunk_ids=[])
    receipt = finish(e, p, b, records=[record])
    assert len(receipt["record_ids"]) == 1
    with e.connect(p) as db:
        assert c in db.execute("SELECT metadata FROM records").fetchone()[0]


def test_entity_relation_validation_redaction(setup):
    e, p = setup
    b = claim_extraction(e, p, "codex", "s")
    c = b["chunks"][0]["chunk_id"]
    ent = {
        "id": "db",
        "kind": "technology",
        "name": "SQLite",
        "evidence": [{"chunk_id": c, "quote": "SQLite"}],
    }
    with pytest.raises(ValueError):
        finish(
            e,
            p,
            b,
            entities=[ent],
            relations=[
                {
                    "source_id": "db",
                    "target_id": "foreign",
                    "kind": "uses",
                    "evidence": ent["evidence"],
                }
            ],
        )
    receipt = finish(e, p, b, entities=[dict(ent, name="password=hiddenvalue")])
    with e.connect(p) as db:
        assert "hiddenvalue" not in db.execute("SELECT name FROM entities").fetchone()[0]
    assert receipt["entity_ids"]


def test_exclusions_and_documents(setup):
    e, p = setup
    for n, role, metadata in [
        ("tool", "assistant", {"tool_name": "project_context.complete_extraction"}),
        ("packet", "assistant", {"retrieval_packet": True}),
        ("system", "system", {}),
    ]:
        e.record_event(
            p,
            {
                "source": "codex",
                "source_id": n,
                "session_id": "s",
                "role": role,
                "body": "Excluded",
                "metadata": metadata,
            },
        )
    e.record_event(
        p,
        {
            "source": "authoritative-document",
            "source_id": "doc",
            "session_id": "s",
            "role": "document",
            "body": "Document body",
        },
    )
    b = claim_extraction(e, p, "codex", "s")
    assert {c["body"] for c in b["chunks"]} == {"Use SQLite.", "Document body"}


def test_existing_project_endpoints_and_revision_provenance(setup):
    import json

    e, p = setup
    e.record_event(
        p,
        {
            "source": "codex",
            "source_id": "one",
            "session_id": "s",
            "role": "user",
            "body": "Use SQLite version two.",
        },
    )
    b = claim_extraction(e, p, "codex", "s")
    assert {c["revision"] for c in b["chunks"]} == {1, 2}
    old = next(c for c in b["chunks"] if c["revision"] == 1)
    ev = [{"chunk_id": old["chunk_id"], "quote": "Use SQLite."}]
    entity = {"id": "db", "kind": "technology", "name": "SQLite", "evidence": ev}
    r = finish(
        e,
        p,
        b,
        entities=[entity],
        relations=[{"source_id": "db", "target_id": "db", "kind": "uses", "evidence": ev}],
    )
    with e.connect(p) as db:
        data = json.loads(
            db.execute(
                "SELECT metadata FROM relations WHERE relation_id=?", (r["relation_ids"][0],)
            ).fetchone()[0]
        )
        assert data["extraction"]["evidence"][0]["revision"] == 1


def test_current_session_eligible_through_deep_backlog(setup):
    e, p = setup
    for n in range(110):
        e.record_event(
            p,
            {
                "source": "codex",
                "source_id": str(n),
                "session_id": "old",
                "role": "user",
                "body": "Old evidence",
            },
        )
    e.record_event(
        p,
        {
            "source": "codex",
            "source_id": "new",
            "session_id": "active",
            "role": "user",
            "body": "New decision",
        },
    )
    batch = claim_extraction(e, p, "codex", "active")
    assert "New decision" in {c["body"] for c in batch["chunks"]}
    assert "Old evidence" in {c["body"] for c in batch["chunks"]}


def test_reject_unsupported_client(setup):
    e, p = setup
    with pytest.raises(ValueError):
        claim_extraction(e, p, "unsupported", "s")


def test_latest_source_starts_at_first_chunk(setup):
    e, p = setup
    e.record_event(
        p,
        {
            "source": "codex",
            "source_id": "long",
            "session_id": "s",
            "role": "user",
            "body": "FIRST" + "x" * 20000,
        },
    )
    b = claim_extraction(e, p, "codex", "s")
    assert any(c["body"].startswith("FIRST") for c in b["chunks"])
    assert all("offset_bytes" in c and "total_bytes" in c for c in b["chunks"])


def test_confirmation_body_must_match_authoritative_reference(setup):
    e, p = setup
    e.record_event(
        p,
        {
            "source": "codex",
            "source_id": "assistant",
            "session_id": "s",
            "role": "assistant",
            "body": "Invented decision.",
        },
    )
    b = claim_extraction(e, p, "codex", "s")
    refs = [{"chunk_id": c["chunk_id"], "quote": c["body"]} for c in b["chunks"]]
    record = {
        "kind": "decision",
        "title": "Invented",
        "body": "Invented decision.",
        "status": "confirmed",
        "evidence": refs,
    }
    with pytest.raises(ValueError):
        finish(e, p, b, records=[record])
    assert extraction_status(e, p)["completed_batches"] == 0


def test_expiry_boundary_cannot_strand_pending_chunks(setup, monkeypatch):
    from project_context import extraction

    e, p = setup
    b = claim_extraction(e, p, "codex", "s")
    with e.connect(p) as db:
        db.execute("UPDATE extraction_batches SET expires_at=100")
    times = iter([99.0, 101.0])
    monkeypatch.setattr(extraction.time, "time", lambda: next(times))
    extraction_status(e, p)
    monkeypatch.setattr(extraction.time, "time", lambda: 102.0)
    fresh = claim_extraction(e, p, "codex", "s")
    assert fresh["chunks"] == b["chunks"]


def test_migrate_draft_v2_chunks_preserving_provenance(setup):
    import sqlite3

    from project_context import storage

    e, p = setup
    b = claim_extraction(e, p, "codex", "s")
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE extraction_chunks DROP COLUMN offset_bytes")
        db.execute("ALTER TABLE extraction_chunks DROP COLUMN total_bytes")
        db.execute("DELETE FROM schema_migrations WHERE version>2")
        db.execute("INSERT OR IGNORE INTO schema_migrations VALUES(2,datetime('now'))")
    with e.connect(p) as db:
        row = db.execute("SELECT * FROM extraction_chunks").fetchone()
        assert row["chunk_id"] == b["chunks"][0]["chunk_id"]
        assert row["offset_bytes"] == 0
        assert row["total_bytes"] == len(b"Use SQLite.")
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == (
            storage.SCHEMA_VERSION
        )
    assert path.with_suffix(f".pre-v{storage.SCHEMA_VERSION}.sqlite").exists()
    assert finish(e, p, b)["batch_id"] == b["batch_id"]


def test_reclaim_same_session_returns_unfinished_batch(setup):
    e, p = setup
    original = claim_extraction(e, p, "codex", "s")
    again = claim_extraction(e, p, "codex", "s")
    assert again["batch_id"] == original["batch_id"]
    assert again["lease_token"] == original["lease_token"]
    assert again["chunks"] == original["chunks"]


def test_confirmed_title_is_derived_from_authoritative_body(setup):
    e, p = setup
    b = claim_extraction(e, p, "codex", "s")
    receipt = finish(
        e,
        p,
        b,
        records=[
            {
                "kind": "decision",
                "title": "Use PostgreSQL instead",
                "body": "Use SQLite.",
                "status": "confirmed",
                "evidence": [{"chunk_id": b["chunks"][0]["chunk_id"], "quote": "Use SQLite."}],
            }
        ],
    )
    with e.connect(p) as db:
        row = db.execute(
            "SELECT title FROM records WHERE record_id=?", (receipt["record_ids"][0],)
        ).fetchone()
        assert row["title"] == "Use SQLite."


def _queued_user_bodies(e, p):
    with e.connect(p) as db:
        return sorted(
            row[0]
            for row in db.execute(
                "SELECT body FROM extraction_chunks WHERE role='user' AND source='claude-code'"
            )
        )


def _prompt_hook(e, p, turn, body):
    e.record_event(
        p,
        {
            "source": "claude-code",
            "session_id": "live",
            "source_id": f"prompt:{turn}:rev",
            "role": "user",
            "body": body,
        },
    )


def _transcript(e, p, message_id, body):
    e.record_event(
        p,
        {
            "source": "claude-code",
            "session_id": "live",
            "source_id": message_id,
            "role": "user",
            "body": body,
            "metadata": {"capture_origin": "transcript"},
        },
    )


@pytest.mark.parametrize("transcript_first", [False, True])
def test_prompt_captured_by_hook_and_transcript_is_queued_once(setup, transcript_first):
    e, p = setup
    if transcript_first:
        _transcript(e, p, "m1", "Fix both.")
        _prompt_hook(e, p, "t1", "Fix both.")
    else:
        _prompt_hook(e, p, "t1", "Fix both.")
        _transcript(e, p, "m1", "Fix both.")
    claim_extraction(e, p, "claude-code", "live")
    assert _queued_user_bodies(e, p) == ["Fix both."]


def test_dedup_survives_a_claim_between_hook_and_transcript(setup):
    e, p = setup
    _prompt_hook(e, p, "t1", "Fix both.")
    claim_extraction(e, p, "claude-code", "live")
    _transcript(e, p, "m1", "Fix both.")
    extraction_status(e, p)
    assert _queued_user_bodies(e, p) == ["Fix both."]


def test_genuinely_repeated_prompts_remain_distinct(setup):
    e, p = setup
    for turn in ("1", "2"):
        _prompt_hook(e, p, f"t{turn}", "yes")
        _transcript(e, p, f"m{turn}", "yes")
    extraction_status(e, p)
    assert _queued_user_bodies(e, p) == ["yes", "yes"]


def test_prompts_without_a_second_capture_are_all_queued(setup):
    e, p = setup
    _prompt_hook(e, p, "t1", "Only the hook saw this.")
    _transcript(e, p, "m9", "Only the transcript saw this.")
    extraction_status(e, p)
    assert _queued_user_bodies(e, p) == [
        "Only the hook saw this.",
        "Only the transcript saw this.",
    ]
