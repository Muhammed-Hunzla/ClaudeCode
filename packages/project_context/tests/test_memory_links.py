"""Per-turn memory links, the related pointer and the once-per-session extraction schema."""

import json

import pytest

from project_context import retrieval
from project_context.engine import Engine
from project_context.extraction import (
    LINK_KINDS,
    MAX_CANDIDATES,
    MAX_LINKS,
    SCHEMA_LOCATOR,
    batch_terms,
    claim_extraction,
    complete_extraction,
)


@pytest.fixture
def engine(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    e = Engine(tmp_path / "registry")
    return e, e.register(root)["project_id"]


def _event(e, p, body, source_id, session="s"):
    return e.record_event(
        p,
        {
            "source": "codex",
            "source_id": source_id,
            "session_id": session,
            "role": "user",
            "body": body,
        },
    )["event_id"]


def _fact(e, p, title, body=None):
    event = _event(e, p, body or title, "seed-" + title)
    return e.record_record(p, "finding", title, [event], "proposed", body=body or title)[
        "record_id"
    ]


def _drain(e, p, session="s"):
    """Complete every batch already waiting so the next claim sees only new events."""
    while True:
        b = claim_extraction(e, p, "codex", session, full_schema=True)
        if not b["chunks"]:
            return
        _finish(e, p, b, session=session)


def _finish(e, p, b, session="s", **kw):
    payload = {
        "records": [],
        "entities": [],
        "relations": [],
        "reviewed_chunk_ids": [c["chunk_id"] for c in b["chunks"]],
    }
    payload.update(kw)
    return complete_extraction(e, p, "codex", session, b["batch_id"], b["lease_token"], **payload)


def _evidence(b):
    chunk = b["chunks"][0]
    return [{"chunk_id": chunk["chunk_id"], "quote": chunk["body"][:20]}]


def _new_fact(b, sid="new"):
    return {
        "id": sid,
        "kind": "decision",
        "title": "Use the swap script",
        "body": "Use the swap script",
        "status": "proposed",
        "evidence": _evidence(b),
    }


# ---------------------------------------------------------------- Task 1: candidates


def test_batch_terms_rank_by_frequency():
    terms = batch_terms(["swap swap rollback", "swap backup rollback", "the a of"])
    assert terms[:3] == ["swap", "rollback", "backup"]
    assert len(batch_terms([f"word{n} " for n in range(100)])) <= 40


def test_claim_offers_and_stores_current_candidates(engine):
    e, p = engine
    keep = _fact(e, p, "Swap script backs up project memory stores before copying")
    gone = _fact(e, p, "Swap script rollback restores the stores")
    _drain(e, p)
    with e.connect(p) as db:
        db.execute("UPDATE records SET status='superseded' WHERE record_id=?", (gone,))
    _event(e, p, "We ran the swap script and the rollback check today.", "turn-1")
    b = claim_extraction(e, p, "codex", "s")
    offered = {c["id"] for c in b["link_candidates"]}
    assert keep in offered and gone not in offered
    assert all(set(c) == {"id", "kind", "title"} for c in b["link_candidates"])
    with e.connect(p) as db:
        stored = {
            r[0]
            for r in db.execute(
                "SELECT record_id FROM batch_link_candidates WHERE batch_id=?", (b["batch_id"],)
            )
        }
    assert stored == offered


def test_candidates_are_capped_and_titles_cut(engine):
    e, p = engine
    for n in range(MAX_CANDIDATES + 4):
        _fact(e, p, f"Swap detail number {n} " + "long words " * 20)
    _drain(e, p)
    _event(e, p, "The swap detail matters.", "turn-1")
    b = claim_extraction(e, p, "codex", "s")
    assert len(b["link_candidates"]) == MAX_CANDIDATES
    assert all(len(c["title"].encode()) <= 64 for c in b["link_candidates"])


def test_no_candidates_means_no_field(engine):
    e, p = engine
    _event(e, p, "Completely unrelated words here.", "turn-1")
    b = claim_extraction(e, p, "codex", "s")
    assert "link_candidates" not in b


# ---------------------------------------------------------------- Task 2: saving links


def _batch_with_candidate(e, p):
    target = _fact(e, p, "Swap script backs up project memory stores")
    _drain(e, p)
    _event(e, p, "Decided to use the swap script for the backup.", "turn-1")
    b = claim_extraction(e, p, "codex", "s")
    assert target in {c["id"] for c in b["link_candidates"]}
    return b, target


def test_link_to_an_offered_fact_is_stored(engine):
    e, p = engine
    b, target = _batch_with_candidate(e, p)
    link = {"source_id": "new", "target_id": target, "kind": "depends_on", "evidence": _evidence(b)}
    receipt = _finish(e, p, b, records=[_new_fact(b)], relations=[link])
    assert len(receipt["relation_ids"]) == 1 and "skipped_relations" not in receipt
    with e.connect(p) as db:
        row = db.execute("SELECT source_id,target_id,kind FROM relations").fetchone()
    assert (row[0], row[1], row[2]) == (receipt["record_ids"][0], target, "depends_on")


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"kind": "owns"}, "kind"),
        ({"target_id": "not-offered"}, "end"),
        ({"target_id": "new"}, "self"),
    ],
)
def test_invalid_links_are_skipped_and_facts_still_save(engine, change, reason):
    e, p = engine
    b, target = _batch_with_candidate(e, p)
    link = {"source_id": "new", "target_id": target, "kind": "supports", "evidence": _evidence(b)}
    link.update(change)
    receipt = _finish(e, p, b, records=[_new_fact(b)], relations=[link])
    assert receipt["record_ids"] and not receipt["relation_ids"]
    assert receipt["skipped_relations"][0]["reason"] == reason


def test_unoffered_existing_fact_is_not_a_valid_end(engine):
    e, p = engine
    b, _target = _batch_with_candidate(e, p)
    hidden = _fact(e, p, "Unrelated fact about colours")
    link = {"source_id": "new", "target_id": hidden, "kind": "related", "evidence": _evidence(b)}
    receipt = _finish(e, p, b, records=[_new_fact(b)], relations=[link])
    assert receipt["skipped_relations"][0]["reason"] == "end"


def test_links_past_the_cap_are_skipped(engine):
    e, p = engine
    b, target = _batch_with_candidate(e, p)
    facts = [_new_fact(b, f"n{i}") for i in range(MAX_LINKS + 2)]
    links = [
        {"source_id": f"n{i}", "target_id": target, "kind": "related", "evidence": _evidence(b)}
        for i in range(MAX_LINKS + 2)
    ]
    receipt = _finish(e, p, b, records=facts, relations=links)
    assert len(receipt["relation_ids"]) <= MAX_LINKS
    assert any(s["reason"] == "cap" for s in receipt["skipped_relations"])


def test_link_kinds_are_the_agreed_five():
    assert set(LINK_KINDS) == {"depends_on", "supports", "contradicts", "updates", "related"}


# ---------------------------------------------------------------- Task 3: schema once


def test_schema_is_sent_once_per_session_and_after_a_reset(engine):
    e, p = engine
    turn = iter(range(100))

    def claim(session="s", **kw):
        _event(e, p, f"Event number {next(turn)} with some words.", f"e{next(turn)}", session)
        b = claim_extraction(e, p, "codex", session, **kw)
        _finish(e, p, b, session=session)
        return b

    assert "submission_schema" in claim()
    second = claim()
    assert "submission_schema" not in second and second["schema_ref"].startswith(SCHEMA_LOCATOR)
    assert "submission_schema" in claim("other")
    retrieval.reset_shown(e, p, "codex", "s", "compact")
    assert "submission_schema" in claim()
    assert "schema_ref" in claim()
    assert "submission_schema" in claim(full_schema=True)


def test_nothing_to_review_sends_no_schema(engine):
    e, p = engine
    b = claim_extraction(e, p, "codex", "s")
    assert not b["chunks"] and "submission_schema" not in b and "schema_ref" not in b


def test_schema_error_carries_the_compact_schema(engine):
    e, p = engine
    _event(e, p, "Some words.", "e1")
    b = claim_extraction(e, p, "codex", "s")
    with pytest.raises(ValueError) as error:
        _finish(e, p, b, records=[{"kind": "decision"}])
    assert '"reviewed_chunk_ids"' in str(error.value) and "\n" not in str(error.value)


# ---------------------------------------------------------------- Task 4: related pointer


def _linked_pair(e, p):
    a = _fact(e, p, "Rollback restores memory stores from the backup folder")
    b = _fact(e, p, "Deployment checklist for the Tuesday release window")
    with e.connect(p) as db:
        db.execute(
            "INSERT INTO relations(relation_id,source_id,target_id,kind) VALUES('r1',?,?,'depends_on')",
            (a, b),
        )
    return a, b


def test_lookup_adds_one_related_pointer(engine, monkeypatch):
    e, p = engine
    monkeypatch.delenv("PROJECT_CONTEXT_RELATED", raising=False)
    a, b = _linked_pair(e, p)
    chosen = retrieval.pointers(
        e, p, "How does rollback restore memory stores from backup?", "codex", "q"
    )
    locators = [x.locator for x in chosen]
    assert f"fetch:{a}" in locators and f"fetch:{b}" in locators
    related = next(x for x in chosen if x.locator == f"fetch:{b}")
    assert related.kind == "related"
    assert len(chosen) <= retrieval.POINTER_LIMIT


def test_related_pointer_never_repeats_or_shows_superseded(engine, monkeypatch):
    e, p = engine
    monkeypatch.delenv("PROJECT_CONTEXT_RELATED", raising=False)
    _a, b = _linked_pair(e, p)
    with e.connect(p) as db:
        db.execute("UPDATE records SET status='superseded' WHERE record_id=?", (b,))
    chosen = retrieval.pointers(
        e, p, "How does rollback restore memory stores from backup?", "codex", "q"
    )
    assert f"fetch:{b}" not in [x.locator for x in chosen]


def test_related_pointer_can_be_switched_off(engine, monkeypatch):
    e, p = engine
    monkeypatch.setenv("PROJECT_CONTEXT_RELATED", "0")
    _a, b = _linked_pair(e, p)
    chosen = retrieval.pointers(
        e, p, "How does rollback restore memory stores from backup?", "codex", "q"
    )
    assert f"fetch:{b}" not in [x.locator for x in chosen]


# ---------------------------------------------------------------- Task 5: the picture


def test_link_appears_in_the_wiki_relationships(engine):
    from project_context.routing import publish_context

    e, p = engine
    _a, _b = _linked_pair(e, p)
    path = publish_context(e, p)["path"]
    from pathlib import Path

    pages = list(Path(path).parent.glob("wiki/rev-*/record-*.md"))
    text = "\n".join(page.read_text() for page in pages)
    assert "## Relationships" in text and "- depends_on: [[" in text
    assert json  # json import kept for future assertions on metadata
