"""Opt-in declared synthetic scale workload; never touches user archives."""

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from statistics import quantiles

import pytest

from project_context.engine import Engine


@pytest.mark.skipif(
    os.environ.get("PROJECT_CONTEXT_SCALE") != "1", reason="opt-in 100k synthetic benchmark"
)
def test_declared_scale_and_fifty_labeled_queries(tmp_path):
    engine = Engine(tmp_path / "registry")
    ids = []
    for i in range(100):
        root = tmp_path / f"project{i}"
        root.mkdir()
        ids.append(engine.register(root)["project_id"])
    active = ids[0]
    started = time.perf_counter()
    rows = [
        (
            f"bulk{i}",
            "fixture",
            f"m{i}",
            f"s{i % 10}",
            "user",
            f"Requirement reference{i:06d} belongs to component{i % 50:02d}",
            str(i),
            1,
            "2026-10-28T00:00:00Z",
            "{}",
        )
        for i in range(100000)
    ]
    with engine.connect(active) as db:
        db.executemany(
            "INSERT INTO events(event_id,source,source_id,session_id,role,body,content_hash,revision,captured_at,metadata) VALUES(?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        db.executemany(
            "INSERT INTO events_fts(event_id,body) VALUES(?,?)", [(r[0], r[5]) for r in rows]
        )
        db.execute("UPDATE metadata SET value='100000' WHERE key='revision'")
        db.executemany(
            "INSERT INTO records(record_id,kind,title,body,status,source_event_ids,created_at,metadata) VALUES(?,'decision',?,?,'confirmed',?,'2026-10-28T00:00:00Z','{}')",
            [
                (
                    f"record{i}",
                    f"Component {i} decision",
                    f"Use reference{i:06d}",
                    json.dumps([f"bulk{i}"]),
                )
                for i in range(1000)
            ],
        )
    bulk_seconds = time.perf_counter() - started
    latencies = []
    hits = 0
    for i in range(50):
        target = i * 1999
        started = time.perf_counter()
        packet = engine.search_context(active, f"reference{target:06d}")
        latencies.append(time.perf_counter() - started)
        hits += int(f"bulk{target}" in [item["event_id"] for item in packet["evidence"]])

    def capture(session):
        durations = []
        for turn in range(10):
            started = time.perf_counter()
            engine.record_event(
                active,
                {
                    "source": "benchmark",
                    "session_id": str(session),
                    "source_id": str(turn),
                    "body": f"Concurrent session {session} turn {turn}",
                },
            )
            durations.append(time.perf_counter() - started)
        return durations

    with ThreadPoolExecutor(max_workers=10) as pool:
        captures = [duration for values in pool.map(capture, range(10)) for duration in values]
    prompt_latencies = []
    for index in range(10):
        started = time.perf_counter()
        engine.prepare_prompt(
            active,
            "codex",
            "prompt-benchmark",
            str(index),
            "1",
            f"Find reference{index * 1999:06d}",
        )
        prompt_latencies.append(time.perf_counter() - started)
    prompt_p95 = quantiles(prompt_latencies, n=20)[18]
    assert hits == 50
    assert engine.get_project_status(active)["events"] == 100110
    assert engine.get_project_status(ids[1])["events"] == 0
    retrieval_p95 = quantiles(latencies, n=20)[18]
    capture_p95 = quantiles(captures, n=20)[18]
    assert retrieval_p95 < 1
    assert capture_p95 < 2
    assert prompt_p95 < 1
    print(
        json.dumps(
            {
                "registered_projects": 100,
                "active_events": 100110,
                "concurrent_sessions": 10,
                "structured_records": 1000,
                "full_prompt_count": 10,
                "full_prompt_p95_seconds": round(prompt_p95, 4),
                "labeled_queries": 50,
                "exact_reference_recall": hits / 50,
                "bulk_seed_seconds": round(bulk_seconds, 3),
                "retrieval_p95_seconds": round(retrieval_p95, 4),
                "capture_p95_seconds": round(capture_p95, 4),
            }
        )
    )
