import subprocess

import pytest

from project_context.engine import Engine


@pytest.fixture
def setup(tmp_path):
    engine = Engine(tmp_path / "registry")
    a = tmp_path / "a"
    a.mkdir()
    b = tmp_path / "b"
    b.mkdir()
    return (
        engine,
        engine.register(a, "Alpha")["project_id"],
        engine.register(b, "Beta")["project_id"],
    )


def event(text="Header desktop tests passed", **kw):
    return dict(source="codex", source_id="m1", session_id="s1", role="user", body=text, **kw)


def test_resolution_precedence_and_isolation(setup):
    e, a, b = setup
    e.bind_session("codex", "s", a)
    assert e.resolve_project("codex", "s")["project_id"] == a
    assert e.resolve_project("codex", "s", "Beta")["project_id"] == b
    assert e.resolve_project("codex", "unknown")["status"] == "needs_project"
    with pytest.raises(ValueError):
        e.project_root("../a")


def test_git_ignore_before_storage(tmp_path):
    root = tmp_path / "git"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    e = Engine(tmp_path / "reg")
    e.register(root)
    assert (
        subprocess.run(
            ["git", "check-ignore", ".project-memory/memory.sqlite"],
            cwd=root,
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )
    with e.connect(e.register(root)["project_id"]) as db:
        assert db.execute("pragma journal_mode").fetchone()[0] == "wal"


def test_idempotent_revisions_and_repeated_text(setup):
    e, a, _ = setup
    first = e.record_event(a, event())
    assert e.record_event(a, event()) == dict(first, inserted=False)
    second = e.record_event(a, event("Header revised"))
    assert second["event_id"] != first["event_id"]
    assert e.record_event(a, dict(event(), source_id="m2"))["inserted"]
    with e.connect(a) as db:
        assert db.execute("select count(*) from events").fetchone()[0] == 3


def test_redacts_nested_secrets_and_preserves_body(setup):
    e, a, _ = setup
    r = e.record_event(
        a, event("api_key=supersecretvalue and safe", metadata={"password": "never-store"})
    )
    result = e.fetch_evidence(a, [r["event_id"]])
    assert "supersecretvalue" not in str(result)
    assert "never-store" not in str(result)
    assert "[REDACTED]" in str(result)


def test_cross_client_retrieval_budget_and_current_query_exclusion(setup):
    e, a, b = setup
    receipt = e.record_event(a, event())
    packet = e.prepare_prompt(a, "claude-code", "s2", "t1", "1", "header tests", 1000)
    assert receipt["event_id"] in [x["event_id"] for x in packet["evidence"]]
    assert packet["token_count"] <= 1000
    no = e.prepare_prompt(a, "codex", "s3", "t2", "1", "unicornunknown", 1000)
    assert no["evidence"] == []
    assert e.fetch_evidence(b, [receipt["event_id"]])["evidence"] == []
    with e.connect(a) as db:
        assert db.execute("select count(*) from retrievals").fetchone()[0] == 2
    assert e.search_context(a, 'header " OR * ; --', budget_tokens=10)["token_count"] <= 10


def test_decision_provenance_and_supersession(setup):
    e, a, b = setup
    receipt = e.record_event(a, event("Approve shared header"))
    with pytest.raises(ValueError, match="project"):
        e.record_decision(b, "Shared header", [receipt["event_id"]], "confirmed")
    old = e.record_decision(a, "Shared header", [receipt["event_id"]], "confirmed")
    new = e.record_decision(
        a, "Separate header", [receipt["event_id"]], "confirmed", supersedes=old["record_id"]
    )
    with e.connect(a) as db:
        assert (
            db.execute(
                "select status from records where record_id=?", (old["record_id"],)
            ).fetchone()[0]
            == "superseded"
        )
    assert new["status"] == "confirmed"
    assistant = e.record_event(a, dict(event("Tests passed"), role="assistant", source_id="m3"))
    with pytest.raises(ValueError, match="confirm"):
        e.record_decision(a, "Tests passed", [assistant["event_id"]], "confirmed")


def test_moved_project_keeps_identity_and_ambiguous_names(tmp_path):
    e = Engine(tmp_path / "registry")
    a = tmp_path / "a"
    a.mkdir()
    registered = e.register(a, "Same")
    b = tmp_path / "b"
    a.rename(b)
    assert e.register(b, "Same")["project_id"] == registered["project_id"]
    c = tmp_path / "c"
    c.mkdir()
    e.register(c, "Same")
    assert e.resolve_project("codex", "s", "Same")["status"] == "needs_project"


def test_worktree_shares_identity_and_tracked_store_rejected(tmp_path):
    root = tmp_path / "main"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "--allow-empty",
            "-qm",
            "initial",
        ],
        check=True,
    )
    worktree = tmp_path / "worktree"
    subprocess.run(
        ["git", "-C", str(root), "worktree", "add", "-qb", "other", str(worktree)], check=True
    )
    e = Engine(tmp_path / "reg")
    assert e.register(worktree)["project_id"] == e.register(root)["project_id"]
    tracked = tmp_path / "tracked"
    tracked.mkdir()
    subprocess.run(["git", "init", "-q", str(tracked)], check=True)
    (tracked / ".project-memory").mkdir()
    (tracked / ".project-memory" / "leak").write_text("evidence")
    subprocess.run(["git", "-C", str(tracked), "add", ".project-memory"], check=True)
    with pytest.raises(ValueError, match="tracked"):
        e.register(tracked)
    assert not (tracked / ".project-memory" / "memory.sqlite").exists()


def test_invalid_events_and_budget_do_not_write(setup):
    e, a, _ = setup
    with pytest.raises(ValueError):
        e.record_event(a, {"body": "no identity"})
    with pytest.raises(ValueError):
        e.search_context(a, "header", budget_tokens=-1)
    assert e.get_project_status(a)["events"] == 0


def test_current_revision_does_not_hide_historical_evidence(setup):
    e, a, _ = setup
    original = e.record_event(a, event("Use cobalt header"))
    revised = e.record_event(a, event("Use emerald header"))
    assert e.search_context(a, "cobalt")["evidence"] == []
    assert original["event_id"] in [
        r["event_id"] for r in e.search_context(a, "cobalt", {"include_history": True})["evidence"]
    ]
    assert revised["event_id"] in [
        r["event_id"] for r in e.search_context(a, "emerald")["evidence"]
    ]


def test_prompt_retry_does_not_use_earlier_current_prompt_revision(setup):
    e, a, _ = setup
    e.prepare_prompt(a, "codex", "retry", "turn", "1", "uniqueunrecordedvalue")
    packet = e.prepare_prompt(a, "codex", "retry", "turn", "2", "uniqueunrecordedvalue")
    assert packet["evidence"] == []


def test_prompt_records_audit_for_router_failure(setup, monkeypatch):
    e, a, _ = setup
    from project_context import routing

    def fail(*args):
        raise OSError("router unavailable")

    monkeypatch.setattr(routing, "select_routes", fail)
    packet = e.prepare_prompt(a, "codex", "s", "turn", "1", "header")
    assert packet["status"] == "degraded"
    with e.connect(a) as db:
        assert db.execute("select status from retrievals").fetchone()[0] == "degraded"


def test_generic_records_people_and_conflicts_keep_provenance(setup):
    e, a, _ = setup
    receipt = e.record_event(a, event("User approves header; tests unverified"))
    first = e.record_record(
        a,
        kind="task",
        title="Implement header",
        source_event_ids=[receipt["event_id"]],
        status="proposed",
    )
    assert first["kind"] == "task"
    one = e.record_entity(a, kind="person", name="Alex", source="slack", source_id="U1")
    two = e.record_entity(a, kind="person", name="Alex", source="slack", source_id="U2")
    assert one["entity_id"] != two["entity_id"]
    assert (
        e.record_entity(a, kind="person", name="Alex Updated", source="slack", source_id="U1")[
            "entity_id"
        ]
        == one["entity_id"]
    )
    decision = e.record_decision(a, "Use header", [receipt["event_id"]], "confirmed")
    opposing = e.record_decision(
        a, "No header", [receipt["event_id"]], "confirmed", contradicts=decision["record_id"]
    )
    with e.connect(a) as db:
        assert (
            db.execute(
                "SELECT status FROM records WHERE record_id=?", (decision["record_id"],)
            ).fetchone()[0]
            == "disputed"
        )
        assert (
            db.execute(
                "SELECT kind FROM relations WHERE source_id=?", (opposing["record_id"],)
            ).fetchone()[0]
            == "contradicts"
        )


def test_explicit_project_ref_updates_binding_only_after_resolution(setup):
    e, a, b = setup
    e.bind_session("codex", "s", a)
    assert e.resolve_project("codex", "s", "Beta")["project_id"] == b
    assert e.resolve_project("codex", "s")["project_id"] == b


def test_json_and_pem_secrets_redacted_before_persistence(setup):
    e, a, _ = setup
    secret = """{"api_key": "literalprivatevalue", "safe": "hello"}
-----BEGIN PRIVATE KEY-----
private-key-material
-----END PRIVATE KEY-----"""
    r = e.record_event(a, event(secret))
    with e.connect(a) as db:
        stored = str(
            dict(db.execute("select * from events where event_id=?", (r["event_id"],)).fetchone())
        )
    assert "literalprivatevalue" not in stored
    assert "private-key-material" not in stored
    assert "hello" in stored


def test_future_database_schema_is_not_silently_modified(setup):
    e, a, _ = setup
    with e.connect(a) as db:
        db.execute("INSERT INTO schema_migrations VALUES(999,'future')")
    with pytest.raises(ValueError, match="schema"):
        e.connect(a)


def test_structured_record_title_is_retrievable_with_source(setup):
    e, a, _ = setup
    receipt = e.record_event(a, event("Approved as discussed"))
    record = e.record_decision(
        a, "Use accessible mobile navigation", [receipt["event_id"]], "confirmed"
    )
    packet = e.search_context(a, "navigation")
    assert receipt["event_id"] in [r["event_id"] for r in packet["evidence"]]
    assert record["record_id"] in str(packet)


def test_complete_prompt_packet_uses_conservative_byte_budget(setup):
    import json

    e, a, _ = setup
    e.record_event(a, event("Header requirement " + ("details " * 1000)))
    packet = e.prepare_prompt(a, "codex", "s", "turn", "1", "header", 2000)
    assert len(json.dumps(packet, ensure_ascii=False).encode()) <= 2000
    assert "event_ids" not in packet["routes"]
    assert packet["token_count"] <= 2000


def test_imported_current_prompt_is_excluded_as_supporting_evidence(setup):
    e, a, _ = setup
    imported = e.record_event(
        a,
        {
            "source": "codex",
            "session_id": "s",
            "source_id": "transcript-uuid",
            "role": "user",
            "body": "unknown_current_only",
        },
    )
    packet = e.prepare_prompt(a, "codex", "s", "turn", "1", "unknown_current_only")
    assert imported["event_id"] not in [row["event_id"] for row in packet["evidence"]]


def test_memory_symlink_cannot_escape_project(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "project"
    root.mkdir()
    (root / ".project-memory").symlink_to(outside, target_is_directory=True)
    e = Engine(tmp_path / "registry")
    with pytest.raises(ValueError, match="symlink"):
        e.register(root)
    assert not (outside / "memory.sqlite").exists()


def test_nested_registered_workspace_uses_most_specific_root(tmp_path):
    e = Engine(tmp_path / "registry")
    root = tmp_path / "parent"
    root.mkdir()
    nested = root / "child"
    nested.mkdir()
    e.register(root, "Parent")
    child = e.register(nested, "Child")
    assert (
        e.resolve_project("codex", "new", workspace_roots=[nested])["project_id"]
        == child["project_id"]
    )


def test_prompt_receipt_revision_is_search_snapshot_not_later_write(setup, monkeypatch):
    e, a, _ = setup
    original = e.search_context
    searched = []

    def concurrent_write(*args, **kwargs):
        result = original(*args, **kwargs)
        searched.append(result["project_revision"])
        e.record_event(
            a, {"source": "concurrent", "source_id": f"late{len(searched)}", "body": "Later work"}
        )
        return result

    monkeypatch.setattr(e, "search_context", concurrent_write)
    packet = e.prepare_prompt(a, "codex", "s", "turn", "1", "header")
    assert packet["project_revision"] == searched[-1]
    assert packet["project_revision"] < e.get_project_status(a)["revision"]


def test_edit_reversion_is_new_latest_revision_and_status_changes_persist(setup):
    e, a, _ = setup
    first = e.record_event(a, event("State A"))
    second = e.record_event(a, event("State B"))
    third = e.record_event(a, event("State A"))
    assert third["inserted"] and third["revision"] == 3
    assert third["event_id"] not in {first["event_id"], second["event_id"]}
    assert e.record_event(a, event("State A"))["inserted"] is False
    deleted = e.record_event(a, event("State A", source_status="deleted_remotely"))
    assert deleted["inserted"] and deleted["revision"] == 4
    with e.connect(a) as db:
        assert (
            db.execute(
                "SELECT source_status FROM events ORDER BY revision DESC LIMIT 1"
            ).fetchone()[0]
            == "deleted_remotely"
        )


def test_explicit_source_revision_replay_does_not_revert_current_state(setup):
    e, a, _ = setup
    old = e.record_event(a, event("State A", source_revision="r1"))
    latest = e.record_event(a, event("State B", source_revision="r2"))
    assert e.record_event(a, event("State A", source_revision="r1"))["event_id"] == old["event_id"]
    assert latest["event_id"] in [r["event_id"] for r in e.search_context(a, "State B")["evidence"]]
    assert e.get_project_status(a)["events"] == 2


def test_repeated_cross_client_questions_do_not_displace_actual_fact(setup):
    e, a, _ = setup
    fact = e.record_event(
        a,
        {
            "source": "fixture",
            "source_id": "fact",
            "role": "user",
            "body": "The header color is cobalt blue.",
        },
    )
    for index in range(20):
        e.record_event(
            a,
            {
                "source": "codex" if index % 2 else "claude-code",
                "session_id": f"prior{index}",
                "source_id": str(index),
                "role": "user",
                "body": "What color is the header?",
            },
        )
    packet = e.prepare_prompt(a, "codex", "current", "turn", "1", "What color is the header?", 1400)
    assert fact["event_id"] in [r["event_id"] for r in packet["evidence"]]
    assert all(r["body"] != "What color is the header?" for r in packet["evidence"])


def test_status_reports_processing_policy_reservations_and_source_health(setup):
    from project_context.processing import configure_processing

    e, a, _ = setup
    configure_processing(
        e, a, enabled=True, provider="fake", budget_microunits=100, max_batch_cost_microunits=5
    )
    status = e.get_project_status(a)
    assert status["cloud_enabled"] is True
    assert status["processing_policy"]["provider"] == "fake"
    assert status["source_sync"] == []
    assert status["graph_stale"] is True


@pytest.mark.parametrize(
    "fields",
    [
        {"role": "analysis"},
        {"role": "reasoning"},
        {"channel": "analysis"},
        {"metadata": {"channel": "analysis"}},
        {"metadata": {"channel": "reasoning"}},
    ],
)
def test_hidden_reasoning_channels_are_not_captured(setup, fields):
    e, a, _ = setup
    with pytest.raises(ValueError, match="reasoning"):
        e.record_event(a, dict(event(), **fields))
    assert e.get_project_status(a)["events"] == 0


def test_verbose_prior_failed_answers_do_not_displace_compact_fact(setup):
    e, a, _ = setup
    fact = e.record_event(
        a,
        {
            "source": "fixture",
            "source_id": "fact",
            "role": "user",
            "body": "Shared header verification code: NAV-COBALT-42.",
        },
    )
    for index in range(10):
        e.record_event(
            a,
            {
                "source": "codex",
                "session_id": f"prior{index}",
                "source_id": str(index),
                "role": "assistant",
                "body": "I cannot find the shared header verification code in the available context. You asked what is the shared header verification code, but the recorded context only repeats previous requests about the shared header verification code. Please provide the shared header verification code or source repository so I can answer. "
                * 10,
            },
        )
    packet = e.prepare_prompt(
        a, "codex", "current", "turn", "1", "What is the shared header verification code?", 1400
    )
    assert fact["event_id"] in [r["event_id"] for r in packet["evidence"]]


def test_procedural_prompt_words_do_not_boost_historical_no_hit_response(setup):
    e, a, _ = setup
    for index in range(6):
        fact = e.record_event(
            a,
            {
                "source": "fixture",
                "source_id": "fact",
                "role": "user",
                "body": f"The navigation handoff code is NAV_{index:032d}",
            },
        )
    body = "I can't find a navigation handoff code in the project context. The lookup returned only copies of your request, and its capture warning says the transcript came from a mismatched project, so it may not be reliable. I haven't used any tools, as you asked.\n\nIf you can paste the handoff code or point me to where it's stored, I'll return it as-is."
    e.record_event(
        a,
        {
            "source": "codex",
            "source_id": "failed",
            "session_id": "old",
            "role": "assistant",
            "body": body,
        },
    )
    packet = e.prepare_prompt(
        a,
        "codex",
        "current",
        "turn",
        "1",
        "Return only the current navigation handoff code from project context. Do not use tools.",
        1400,
    )
    assert packet["evidence"][0]["event_id"] == fact["event_id"]


def test_bound_branch_filters_sibling_work_but_labels_unknown_scope(setup):
    e, a, _ = setup
    e.record_session_scope(a, "codex", "main-session", "main", "/project/main")
    e.record_session_scope(a, "codex", "feature-session", "feature", "/project/feature")
    main = e.record_event(
        a,
        {
            "source": "codex",
            "session_id": "main-session",
            "source_id": "main",
            "body": "Header main branch is ready",
        },
    )
    feature = e.record_event(
        a,
        {
            "source": "codex",
            "session_id": "feature-session",
            "source_id": "feature",
            "body": "Header feature branch unfinished",
        },
    )
    unknown = e.record_event(
        a, {"source": "fixture", "source_id": "unknown", "body": "Header shared requirement"}
    )
    packet = e.prepare_prompt(a, "codex", "main-session", "turn", "1", "header", 4000)
    ids = [row["event_id"] for row in packet["evidence"]]
    assert main["event_id"] in ids and unknown["event_id"] in ids
    assert feature["event_id"] not in ids
    assert packet["branch_scope"]["branch"] == "main"
    assert (
        next(row for row in packet["evidence"] if row["event_id"] == unknown["event_id"])["branch"]
        is None
    )


def test_read_only_fallback_uses_existing_evidence_without_schema_writes(setup, monkeypatch):
    from project_context.retrieval import read_only_search

    e, a, _ = setup
    receipt = e.record_event(a, event("Header fallback code COBALT"))

    def broken(*args):
        raise OSError("writer unavailable")

    monkeypatch.setattr(e, "connect", broken)
    result = read_only_search(e, a, "header")
    assert result["status"] == "degraded"
    assert result["audit_persisted"] is False
    assert receipt["event_id"] in [row["event_id"] for row in result["evidence"]]


def test_read_only_fallback_missing_database_is_unavailable(setup):
    import sqlite3

    from project_context.retrieval import read_only_search

    e, a, _ = setup
    (e.project_root(a) / ".project-memory/memory.sqlite").unlink()
    with pytest.raises(sqlite3.OperationalError):
        read_only_search(e, a, "header")
    assert not (e.project_root(a) / ".project-memory/memory.sqlite").exists()


def test_large_source_record_fanout_returns_relevant_excerpt_within_default_budget(setup):
    import json

    e, a, _ = setup
    large = e.record_event(
        a,
        {
            "source": "document",
            "source_id": "long",
            "role": "document",
            "body": "Introduction unrelated material. " * 500
            + "\nMobile navigation must support keyboard focus and Escape key.\n"
            + "Appendix unrelated material. " * 500,
        },
    )
    for index in range(25):
        e.record_decision(
            a,
            f"Mobile navigation requirement {index}: " + ("details " * 40),
            [large["event_id"]],
            "confirmed",
        )
    small = e.record_event(
        a,
        {"source": "fixture", "source_id": "small", "body": "Navigation supports keyboard focus."},
    )
    packet = e.prepare_prompt(
        a, "codex", "current", "turn", "1", "mobile navigation keyboard Escape", 2000
    )
    assert packet["evidence"]
    assert any(
        "Escape" in row["body"] or row["event_id"] == small["event_id"]
        for row in packet["evidence"]
    )
    assert len(json.dumps(packet, ensure_ascii=False).encode()) <= 2000
    assert all(len(row.get("records", [])) <= 2 for row in packet["evidence"])


def test_existing_rows_that_cannot_fit_are_budget_exhausted_not_no_hits(setup):
    e, a, _ = setup
    e.record_event(a, event())
    assert e.search_context(a, "header", budget_tokens=1)["status"] == "budget_exhausted"


def test_small_followup_uses_prior_task_scope_for_router_selection(setup):
    e, a, _ = setup
    fact = e.record_event(
        a,
        {
            "source": "fixture",
            "source_id": "header",
            "body": "Header must support keyboard access.",
        },
    )
    e.prepare_prompt(a, "codex", "s", "first", "1", "Finish the mobile menu")
    packet = e.prepare_prompt(a, "codex", "s", "second", "1", "yes")
    assert fact["event_id"] in [row["event_id"] for row in packet["evidence"]]
    assert "navigation" in packet["routes"]["topic_ids"]
