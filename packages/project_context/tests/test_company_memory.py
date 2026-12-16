"""Task 9 (ADR 0015): a company repo's memory lookups also read its sibling repos.

Never a personal repo, never another company; read-only, bounded, labelled, fetchable by a
qualified id. Fixture: `repos` in conftest.py.
"""

import json
import os
import sqlite3
import time
from pathlib import Path

import pytest
from helpers import add_event, git_init, pointer_lines, prompt_context

from project_context import retrieval, spaces, storage

UNKNOWN = "Unknown project ID"


# --- C. company-wide memory lookups -----------------------------------------------------------


def _seed_company(repos):
    e = repos.engine
    fact = e.record_record(
        repos.ids["api"],
        "decision",
        "Violet rate limiter uses token buckets",
        [add_event(e, repos.ids["api"], "violet rate limiter uses token buckets per tenant")],
        "confirmed",
        body="violet rate limiter uses token buckets per tenant",
    )
    add_event(e, repos.ids["beta"], "violet rate limiter beta secret plan")
    add_event(e, repos.ids["mine"], "violet rate limiter personal secret plan")
    return fact


def test_a_company_prompt_finds_facts_saved_in_a_sibling_repo(repos):
    fact = _seed_company(repos)
    text = prompt_context(
        repos.engine, repos.folders["web"], "how does the violet rate limiter work"
    )
    assert repos.engine.space.id == "acme"
    assert "[api-app]" in text
    assert f"fetch:{repos.ids['api']}:{fact['record_id']}" in text
    assert "beta secret" not in text and "personal secret" not in text


def test_company_search_and_fetch_cover_siblings_but_never_other_spaces(repos):
    fact = _seed_company(repos)
    e = repos.engine
    e.space = spaces.space_for_path(repos.folders["web"])
    packet = e.search_context(repos.ids["web"], "violet rate limiter")
    bodies = [row["body"] for row in packet["evidence"]]
    assert any("token buckets" in body for body in bodies)
    assert not any("secret plan" in body for body in bodies)
    sibling = next(row for row in packet["evidence"] if "token buckets" in row["body"])
    assert sibling["project"] == "api-app"
    assert sibling["event_id"].startswith(repos.ids["api"] + ":")
    fetched = e.fetch_evidence(repos.ids["web"], [f"{repos.ids['api']}:{fact['record_id']}"])
    assert [row["title"] for row in fetched["evidence"]] == [fact["title"]]
    assert fetched["evidence"][0]["project"] == "api-app"
    for foreign in ("beta", "mine"):
        with pytest.raises(ValueError, match=UNKNOWN):
            e.fetch_evidence(repos.ids["web"], [f"{repos.ids[foreign]}:{fact['record_id']}"])


def test_personal_sessions_and_unscoped_engines_never_search_other_stores(repos):
    _seed_company(repos)
    e = repos.engine
    add_event(e, repos.ids["mine2"], "violet rate limiter notes in my other repo")
    text = prompt_context(e, repos.folders["mine"], "how does the violet rate limiter work")
    assert "token buckets" not in text and "other repo" not in text
    e.space = None  # admin view: no company, so no sibling search
    packet = e.search_context(repos.ids["web"], "violet rate limiter")
    assert not any("token buckets" in row["body"] for row in packet["evidence"])


def test_another_company_never_sees_acme_facts(repos):
    _seed_company(repos)
    text = prompt_context(
        repos.engine, repos.folders["beta"], "how does the violet rate limiter work"
    )
    assert repos.engine.space.id == "beta"
    assert "token buckets" not in text and "[api-app]" not in text


def test_sibling_search_is_bounded_and_skips_a_busy_store(repos, monkeypatch):
    _seed_company(repos)
    e = repos.engine
    space = spaces.space_for_path(repos.folders["web"])
    real = storage.connect_read_only

    def busy(root, *args, **kwargs):
        if Path(root) == repos.folders["api"]:
            raise sqlite3.OperationalError("database is locked")
        return real(root, *args, **kwargs)

    monkeypatch.setattr(storage, "connect_read_only", busy)
    notes: list[str] = []
    siblings, _ = retrieval.company_siblings(e, repos.ids["web"], space)
    assert {p["project_id"] for p in siblings} == {repos.ids["api"], repos.ids["docs"]}
    reads = retrieval.sibling_reads(siblings, lambda db: 1, notes)
    assert [p["project_id"] for p, _ in reads] == [repos.ids["docs"]]
    assert notes == ["company memory: api-app skipped (busy)"]
    monkeypatch.setattr(retrieval, "MAX_SIBLINGS", 1)
    capped, capped_notes = retrieval.company_siblings(e, repos.ids["web"], space)
    assert len(capped) == 1 and capped_notes == ["company memory: 1 more repo not searched"]


def test_capture_and_extraction_stay_in_the_session_repo(repos):
    _seed_company(repos)
    e = repos.engine

    def count(name):
        with e.connect(repos.ids[name]) as db:
            return db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    before = count("api")
    prompt_context(e, repos.folders["web"], "how does the violet rate limiter work")
    assert count("api") == before
    assert count("web") >= 1


def test_prompt_hook_latency_with_three_siblings(repos, monkeypatch, capsys):
    """Measured for the report: three siblings against none (MAX_SIBLINGS=0)."""
    e = repos.engine
    extra = repos.root / "Acme" / "extra"
    git_init(extra)
    repos.ids["extra"] = e.register(extra, "extra-app")["project_id"]
    for name in ("api", "docs", "extra"):
        for index in range(30):
            add_event(e, repos.ids[name], f"violet rate limiter note {index} from {name}")
    prompt_context(
        e, repos.folders["web"], "warm up the violet rate limiter lookup", session="warm"
    )

    def measure(session):
        texts, started = [], time.perf_counter()
        for index in range(5):
            prompt = f"violet rate limiter question {index}"
            texts.append(prompt_context(e, repos.folders["web"], prompt, session))
        return (time.perf_counter() - started) / 5, "".join(texts)

    monkeypatch.setattr(retrieval, "MAX_SIBLINGS", 0)
    before, plain = measure("before")
    monkeypatch.setattr(retrieval, "MAX_SIBLINGS", 10)
    after, wide = measure("after")
    # The siblings were really read (at most MAX_SIBLING_POINTERS show, from any of them).
    labels = ("[api-app]", "[docs-app]", "[extra-app]")
    assert not any(label in plain for label in labels)
    assert any(label in wide for label in labels)
    with capsys.disabled():
        print(
            f"\nprompt hook latency: no siblings {before * 1000:.1f} ms, "
            f"3 siblings {after * 1000:.1f} ms"
        )
    assert after - before < 0.5


def test_the_report_numbers_are_json_safe(repos):
    # search_context notices stay JSON-serialisable (MCP returns them as-is).
    _seed_company(repos)
    e = repos.engine
    e.space = spaces.space_for_path(repos.folders["web"])
    json.dumps(e.search_context(repos.ids["web"], "violet rate limiter"))


# --- review 9 (I3, M5): local memory wins ties; siblings cannot crowd it out -----------------


def _sibling(repos, name):
    folder = repos.root / "Acme" / name
    git_init(folder)
    repos.ids[name] = repos.engine.register(folder, f"{name}-app")["project_id"]
    return repos.ids[name]


def test_nine_matching_siblings_never_crowd_out_the_local_fact(repos):
    e = repos.engine
    fact = "orchid scheduler retry policy backs off exponentially with jitter"
    names = ["api", "docs"] + [f"s{index}" for index in range(1, 8)]
    for name in names:
        project = repos.ids[name] if name in repos.ids else _sibling(repos, name)
        add_event(e, project, fact)
    local = add_event(e, repos.ids["web"], fact)
    text = prompt_context(e, repos.folders["web"], "what is the orchid scheduler retry policy")
    lines = pointer_lines(text)
    assert lines, text
    assert f"fetch:{local}" in lines[0] and "-app]" not in lines[0]  # the local fact is first
    siblings = [line for line in lines if "-app]" in line]
    assert 1 <= len(siblings) <= retrieval.MAX_SIBLING_POINTERS == 2


def test_local_items_rank_ahead_of_sibling_items_on_ties(repos):
    e = repos.engine
    e.space = spaces.space_for_path(repos.folders["web"])
    add_event(e, repos.ids["api"], "quartz cache eviction uses least recently used order")
    add_event(e, repos.ids["web"], "quartz cache eviction uses least recently used order")
    terms = retrieval.query_terms("quartz cache eviction order")
    ranked = retrieval._ranked(e, repos.ids["web"], terms, "codex", "t")
    assert retrieval.QUALIFIER not in ranked[0].pointer.locator.removeprefix("fetch:")
    sibling = next(item for item in ranked if "[api-app]" in item.pointer.title)
    assert ranked[0].fused > sibling.fused  # siblings are down-weighted, not just tie-broken


def test_the_sibling_cap_keeps_the_most_recently_active_repos(repos, monkeypatch):
    e = repos.engine
    space = spaces.space_for_path(repos.folders["web"])
    add_event(e, repos.ids["api"], "an api note")
    add_event(e, repos.ids["docs"], "a docs note")
    old, new = 1_000_000_000, 2_000_000_000
    for name, stamp in (("api", old), ("docs", new)):
        for path in (repos.folders[name] / ".project-memory").glob("memory.sqlite*"):
            os.utime(path, (stamp, stamp))
    monkeypatch.setattr(retrieval, "MAX_SIBLINGS", 1)
    capped, notes = retrieval.company_siblings(e, repos.ids["web"], space)
    assert [p["project_id"] for p in capped] == [repos.ids["docs"]]  # not path order (api)
    assert notes == ["company memory: 1 more repo not searched"]


def test_a_fetched_sibling_record_cites_qualified_event_ids(repos):
    # Review 9 (M2): a sibling record's source_event_ids are fetchable as they are given.
    fact = _seed_company(repos)
    e = repos.engine
    e.space = spaces.space_for_path(repos.folders["web"])
    api = repos.ids["api"]
    record = e.fetch_evidence(repos.ids["web"], [f"{api}:{fact['record_id']}"])["evidence"][0]
    cited = json.loads(record["source_event_ids"])
    assert cited and all(item.startswith(api + ":") for item in cited)
    events = e.fetch_evidence(repos.ids["web"], cited)["evidence"]
    assert [row["body"] for row in events] == ["violet rate limiter uses token buckets per tenant"]
    packet = e.search_context(repos.ids["web"], "violet rate limiter token buckets")
    for row in packet["evidence"]:
        for linked in row.get("records", []):
            if "source_event_ids" in linked and linked["record_id"].startswith(api + ":"):
                assert all(i.startswith(api + ":") for i in json.loads(linked["source_event_ids"]))
