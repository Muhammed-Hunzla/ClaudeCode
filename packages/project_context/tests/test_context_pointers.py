import json
import sqlite3
import time
from pathlib import Path

import pytest
from helpers import make_engine

from project_context import (
    code_graph,
    hooks,
    ingest,
    knowledge,
    models,
    retrieval,
    spaces,
    storage,
    wall_guard,
)
from project_context.ingest import clip_text, keyed, redact_secrets
from project_context.retrieval import Pointer

FAKE_SECRET = "ghp_" + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7d"


def add_event(engine, project, source_id, body, *, source="test", session="s1", role="user"):
    return engine.record_event(
        project,
        {
            "source": source,
            "source_id": source_id,
            "session_id": session,
            "role": role,
            "body": body,
        },
    )["event_id"]


def test_pointer_renders_kind_title_level_locator():
    pointer = Pointer("decision", "Use SQLite", "confirmed", "fetch:abc")
    assert pointer.render() == "decision · Use SQLite · confirmed · fetch:abc"


def test_clip_collapses_whitespace_and_bounds_bytes():
    assert retrieval.clip("a\n   b", 10) == "a b"
    clipped = retrieval.clip("é" * 100, 20)
    assert len(clipped.encode()) <= 20
    assert clipped.endswith("…")


@pytest.mark.parametrize("text", ["日本語" * 30, "a😀" * 40, "é" * 99 + "x"])
@pytest.mark.parametrize("limit", [4, 5, 6, 7, 8, 11, 20, 33])
def test_clip_never_splits_a_character(text, limit):
    clipped = retrieval.clip(text, limit)
    assert len(clipped.encode()) <= limit
    clipped.encode("utf-8", errors="strict")
    assert "�" not in clipped


def test_clip_never_cuts_inside_a_redaction_marker():
    text = "x" * 10 + "[REDACTED:token]" + "y" * 40
    for limit in range(8, 40):
        clipped = retrieval.clip(text, limit)
        assert len(clipped.encode()) <= limit
        assert "[REDACTED" not in clipped.replace("[REDACTED:token]", "")
        assert "[RED" not in clipped or "[REDACTED:token]" in clipped


def test_clip_and_ingest_clip_share_one_marker_rule():
    # Same text, same marker straddling the cut: both clippers back up to the marker start.

    text = "ab[REDACTED]cdefghij"
    assert clip_text(text, 6) == "ab…"
    assert retrieval.clip(text, 8) == "ab…"


def test_clip_redacts_a_raw_secret_before_cutting():
    clipped = retrieval.clip("token " + FAKE_SECRET + " end", 100)
    assert FAKE_SECRET not in clipped
    assert clipped == redact_secrets("token " + FAKE_SECRET + " end")


def test_pointer_event_title_and_rendered_block_never_emit_a_raw_secret():
    body = "Key is " + FAKE_SECRET
    assert FAKE_SECRET not in retrieval.event_title(body)
    pointer = Pointer("record", "Key " + FAKE_SECRET, "confirmed", "docs/" + FAKE_SECRET)
    block = retrieval.render_pointers(
        "p" * 36, "ok", [pointer, retrieval.event_pointer({"event_id": "e1", "body": body})]
    )
    assert FAKE_SECRET not in block
    assert FAKE_SECRET[:12] not in block


def test_query_terms_drop_stop_words_and_feed_fts():
    assert retrieval.query_terms("What is the Header colour?") == ["header", "colour"]
    assert retrieval.fts_expression(['a"b', "c"]) == '"a""b" OR "c"'


@pytest.mark.parametrize(
    "prompt",
    [
        'say "hello" NEAR/3 world',
        "colour* AND header OR scheme",
        "-header colour:violet",
        "NEAR(a b) NOT x ^y (unbalanced",
        '"unterminated quote',
        "a-b c:d e* f'g",
    ],
)
def test_awkward_prompts_never_raise_from_fts(tmp_path, prompt):
    engine, project, _ = make_engine(tmp_path)
    add_event(engine, project, "m1", "The header colour is violet near world")
    packet = engine.search_context(project, prompt)
    assert packet["status"] in {"ok", "no_hits", "budget_exhausted"}


def test_coverage_counts_distinct_terms_and_splits_identifiers():
    terms = ["header", "colour", "scheme"]
    assert retrieval.coverage(terms, "render_header_colour()") == pytest.approx(2 / 3)
    assert retrieval.coverage([], "anything") == 0.0
    many = [f"t{i}" for i in range(12)]
    # Share of ALL distinct query terms (was capped at six terms, which let any long prompt
    # reach 1.0 from six incidental words).
    assert retrieval.coverage(many, "t0 t1 t2") == pytest.approx(3 / 12)


def test_coverage_splits_underscores_and_folds_diacritics_on_both_sides():
    assert retrieval.coverage(["render_header"], "render header colour") == 1.0
    assert retrieval.coverage(["render", "header"], "render_header()") == 1.0
    assert retrieval.coverage(["café"], "the cafe menu") == 1.0
    assert retrieval.coverage(["cafe"], "the Café menu") == 1.0
    assert retrieval.coverage(["render_footer"], "render header") == 0.0


def test_multi_part_terms_need_adjacent_parts_like_an_fts_phrase():
    assert retrieval.coverage(["a_b"], "a x b") == 0.0
    assert retrieval.coverage(["a_b"], "b a") == 0.0
    assert retrieval.coverage(["a_b"], "x a b y") == 1.0


def test_five_longest_pointers_fit_about_300_tokens():
    widest = Pointer("requirement" * 3, "x" * 500, "confirmed" * 3, "docs/" + "y" * 400)
    block = retrieval.render_pointers("p" * 36, "no_match", [widest] * 9)
    lines = [line for line in block.splitlines() if line.startswith("- ")]
    assert len(lines) == retrieval.POINTER_LIMIT
    assert len(block.encode()) <= retrieval.POINTER_BLOCK_BYTES
    assert len(block.encode()) / 4 <= 300
    assert block.startswith("PROJECT CONTEXT LOOKUP project=")


def test_event_pointer_uses_first_line_and_fetch_locator():
    pointer = retrieval.event_pointer({"event_id": "e1", "body": "\n  Header is violet\nmore"})
    assert pointer == Pointer("event", "Header is violet", "raw", "fetch:e1")


def test_search_context_still_uses_the_same_terms(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    add_event(engine, project, "m1", "The header colour is violet")
    packet = engine.search_context(project, "What is the header colour?")
    assert "violet" in json.dumps(packet["evidence"])


def test_query_terms_drop_terms_that_fold_to_nothing():
    assert retrieval.query_terms("render _ __ header ___") == ["render", "header"]


def test_pointer_query_drops_uuids_which_would_dilute_coverage():
    # Five hex pieces per id would add five terms that no document contains.
    query = retrieval.pointer_query("violet plan 46F5C2C1-5570-4c5f-8b8e-e551fcab0123 notes")
    assert retrieval.query_terms(query) == ["violet", "plan", "notes"]


def test_pointer_query_drops_pasted_blocks_paths_and_urls():
    query = retrieval.pointer_query(
        'Fix /Users/me/app/x.py and/or https://x.io/a <pasted_content id="1">LOG</pasted_content>'
    )
    assert retrieval.query_terms(query) == ["fix"]
    assert "LOG" not in query and "x.io" not in query and "/Users" not in query


def test_context_paused_by_project_global_or_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("PROJECT_CONTEXT_OFF", raising=False)
    root = tmp_path / "project"
    (root / ".project-memory").mkdir(parents=True)
    assert not retrieval.context_paused(root)
    project_switch = root / ".project-memory/context-off"
    project_switch.write_text("")
    assert retrieval.context_paused(root)
    project_switch.unlink()
    global_switch = tmp_path / "home/.project-context/context-off"
    global_switch.parent.mkdir(parents=True)
    global_switch.write_text("")
    assert retrieval.context_paused(root)
    global_switch.unlink()
    monkeypatch.setenv("PROJECT_CONTEXT_OFF", "1")
    assert retrieval.context_paused(root)
    monkeypatch.setenv("PROJECT_CONTEXT_OFF", "0")
    assert not retrieval.context_paused(root)


@pytest.mark.parametrize("prefix", models.STOP_CONTINUATIONS)
def test_should_skip_stop_continuation_prompts(prefix):
    assert retrieval.should_skip(prefix + " " + "a long machine generated reason " * 5)
    assert retrieval.should_skip("  " + prefix + " more than twenty five characters of text")


def test_strip_pasted_is_linear_on_huge_prompts():
    cases = [
        "<pasted_content " * 60000,
        "<pasted_content id=1>" + "x" * 1_000_000,
        ("<pasted_content a" + "y" * 10 + " ") * 50000,
        "/" + "a/" * 500000,
    ]
    for case in cases:
        started = time.perf_counter()
        retrieval.strip_pasted(case)
        retrieval.pointer_query(case)
        retrieval.should_skip(case)
        assert time.perf_counter() - started < 1.0


def test_context_paused_never_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PROJECT_CONTEXT_OFF", "  mébe\n")
    assert retrieval.context_paused(tmp_path / "missing") is False
    assert retrieval.context_paused(tmp_path / "bad\x00path") is False
    assert not (tmp_path / "home").exists()  # a lookup must not create state directories


def test_context_paused_only_checks_existence_of_a_symlinked_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("PROJECT_CONTEXT_OFF", raising=False)
    root = tmp_path / "project"
    (root / ".project-memory").mkdir(parents=True)
    (root / ".project-memory/context-off").symlink_to(tmp_path / "dangling")
    assert not retrieval.context_paused(root)


@pytest.mark.parametrize(
    "prompt",
    [
        # was test_should_not_skip_real_questions
        "/Users/me/app/main.py has a failing import, please look",
        "What did we decide about the header colour scheme?",
        # was test_path_first_prompts_are_not_slash_commands
        "/etc is full, how do I clean it up safely?",
        "/tmp /var are filling up quickly please help",
        "/var/log/system.log keeps growing, what should I do?",
    ],
)
def test_prompts_that_should_not_skip(prompt):
    assert not retrieval.should_skip(prompt)


@pytest.mark.parametrize(
    "prompt",
    [
        # was test_should_skip_trivial_prompts
        "ok",
        "OK!",
        "thanks",
        "go ahead.",
        "/foo",
        "/review 12",
        "   ",
        "short but real ask",
        '<pasted_content id="1">' + "x" * 400 + "</pasted_content> fix it",
        '<pasted_content id="2"/> and this one',
        # was test_should_skip_acknowledgements_with_unicode_punctuation
        "Thanks…",
        "OK。",
        "Go Ahead!!!",
        "“LGTM”",
        # was test_slash_commands_still_skip
        "/plugin:cmd arg",
        "/foo\nlong text " * 5,
    ],
)
def test_prompts_that_should_skip(prompt):
    assert retrieval.should_skip(prompt)


@pytest.mark.parametrize(
    ("value", "paused"),
    [("false", False), ("", False), ("true", True), ("ON", True), (" Yes ", True), ("0", False)],
)
def test_context_paused_env_values(tmp_path, monkeypatch, value, paused):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("PROJECT_CONTEXT_OFF", value)
    assert retrieval.context_paused(tmp_path) is paused


def test_context_paused_sources_fail_independently(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("PROJECT_CONTEXT_OFF", raising=False)
    (tmp_path / "home/.project-context").mkdir(parents=True)
    (tmp_path / "home/.project-context/context-off").write_text("")
    real_exists = Path.exists

    def exists(self):
        if self.parent.name == ".project-memory":
            raise PermissionError("denied")
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", exists)
    assert retrieval.context_paused(tmp_path / "project") is True


def test_state_path_is_non_creating_and_shared(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert spaces.state_path() == tmp_path / "home/.project-context"
    assert not (tmp_path / "home").exists()
    assert spaces.state_dir() == spaces.state_path()
    assert spaces.state_path().is_dir()


def _fts_ids(engine, project, term):
    with engine.connect(project) as db:
        return [
            row[0]
            for row in db.execute(
                "SELECT record_id FROM records_fts WHERE records_fts MATCH ?", (term,)
            )
        ]


def test_records_fts_tracks_inserts_updates_and_deletes(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "e1", "We chose SQLite storage")
    record = engine.record_record(project, "decision", "Use SQLite storage", [event])
    rid = record["record_id"]
    assert _fts_ids(engine, project, "sqlite") == [rid]
    with engine.connect(project) as db:
        db.execute("UPDATE records SET title='Use Postgres storage' WHERE record_id=?", (rid,))
    assert _fts_ids(engine, project, "postgres") == [rid]
    with engine.connect(project) as db:
        db.execute("DELETE FROM records WHERE record_id=?", (rid,))
    assert _fts_ids(engine, project, "storage") == []


def test_records_fts_backfills_existing_records_once(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "e1", "Adopt pnpm workspaces")
    engine.record_record(project, "decision", "Adopt pnpm workspaces", [event])
    with engine.connect(project) as db:
        db.execute("DELETE FROM records_fts")
        db.execute("DELETE FROM metadata WHERE key='records_fts_backfilled'")
    assert len(_fts_ids(engine, project, "pnpm")) == 1


def test_records_fts_backfill_does_not_rescan_on_every_connect(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "e1", "Adopt pnpm workspaces")
    engine.record_record(project, "decision", "Adopt pnpm workspaces", [event])
    with engine.connect(project) as db:
        db.execute("DELETE FROM records_fts")  # the marker stays: no rebuild on connect
    assert _fts_ids(engine, project, "pnpm") == []


def test_records_fts_backfill_failure_never_blocks_connect(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "e1", "Adopt pnpm workspaces")
    engine.record_record(project, "decision", "Adopt pnpm workspaces", [event])
    with engine.connect(project) as db:
        for name in ("insert", "update", "delete"):
            db.execute(f"DROP TRIGGER records_fts_{name}")
        db.execute("DROP TABLE records_fts")
        db.execute("CREATE TABLE records_fts(unrelated TEXT)")  # backfill INSERT now fails
        db.execute("DELETE FROM metadata WHERE key='records_fts_backfilled'")
    with engine.connect(project) as db:  # opens: the search table is only unavailable
        assert db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 1
        marker = "SELECT 1 FROM metadata WHERE key='records_fts_backfilled'"
        assert db.execute(marker).fetchone() is None  # retried on a later connect


def test_backfill_reraises_the_original_error_when_sqlite_already_rolled_back():
    class AutoRolledBack:
        """SQLite rolled the whole transaction back itself (e.g. disk full): no savepoint."""

        def execute(self, sql, *args):
            if sql.startswith("SELECT"):
                return sqlite3.connect(":memory:").execute("SELECT NULL WHERE 0")
            if sql.startswith("INSERT INTO records_fts"):
                raise sqlite3.OperationalError("database or disk is full")
            if sql.startswith("ROLLBACK TO"):
                raise sqlite3.OperationalError("no such savepoint: records_fts_backfill")
            return None

    with pytest.raises(sqlite3.OperationalError, match="disk is full"):
        storage._backfill_records_fts(AutoRolledBack())


def test_records_fts_indexes_only_redacted_text(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "e1", "Rotate the deploy token")
    engine.record_record(
        project, "finding", f"Deploy token {FAKE_SECRET} leaked", [event], body=FAKE_SECRET
    )
    quarantined = add_event(engine, project, "e2", f"token {FAKE_SECRET}")
    with engine.connect(project) as db:
        indexed = db.execute("SELECT record_id,title,body FROM records_fts").fetchall()
        records = db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        content = db.execute("SELECT * FROM records_fts_content").fetchall()
    assert len(indexed) == records == 1  # records only: no event (quarantined or not)
    assert quarantined not in {row[0] for row in indexed}
    assert all(FAKE_SECRET not in str(tuple(row)) for row in [*indexed, *content])
    assert _fts_ids(engine, project, FAKE_SECRET.lower()) == []


def _shadow_blobs(engine, project):
    with engine.connect(project) as db:
        return b"".join(
            bytes(row[0]) for row in db.execute("SELECT block FROM records_fts_data") if row[0]
        )


def test_forget_purges_records_fts_pointer_tables_and_shown_set(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    keep = add_event(engine, project, "k", "Keep the header sticky")
    engine.record_record(project, "requirement", "Keep the header sticky", [keep])
    event = add_event(engine, project, "e1", "Zanzibarquokka dashboards please")
    target = engine.record_record(project, "requirement", "Zanzibarquokka dashboards", [event])[
        "record_id"
    ]
    retrieval.mark_shown(engine, project, "codex", "s", [f"fetch:{target}"])
    with engine.connect(project) as db:
        db.execute("INSERT INTO pointer_files VALUES('wiki','a.md',1,1)")
        db.execute(
            "INSERT INTO pointer_chunks VALUES('c1','wiki','a.md','decision',"
            "'Zanzibarquokka dashboards','proposed',?)",
            (f"fetch:{target}",),
        )
        db.execute("INSERT INTO pointer_fts VALUES('c1','Zanzibarquokka dashboards','x')")
    assert _fts_ids(engine, project, "zanzibarquokka") == [target]
    assert b"zanzibarquokka" in _shadow_blobs(engine, project)

    result = knowledge.forget(engine, project, target)

    assert result["physical_removal_complete"] is True
    assert _fts_ids(engine, project, "zanzibarquokka") == []
    assert len(_fts_ids(engine, project, "sticky")) == 1
    assert b"zanzibarquokka" not in _shadow_blobs(engine, project)
    assert retrieval.shown_locators(engine, project, "codex", "s") == set()
    with engine.connect(project) as db:
        for table in ("pointer_files", "pointer_chunks", "pointer_fts", "shown_pointers"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
        pointer_data = b"".join(
            bytes(row[0]) for row in db.execute("SELECT block FROM pointer_fts_data") if row[0]
        )
        index_terms = b"".join(
            bytes(row[0]) for row in db.execute("SELECT term FROM records_fts_idx") if row[0]
        )
    assert b"zanzibarquokka" not in pointer_data.lower()
    assert b"quokka" not in index_terms.lower()
    memory = engine.project_root(project) / ".project-memory"
    raw = b"".join(
        (memory / name).read_bytes()
        for name in ("memory.sqlite", "memory.sqlite-wal", "memory.sqlite-shm")
        if (memory / name).exists()
    )
    assert b"quokka" not in raw.lower()


def test_forget_removal_check_repairs_orphaned_search_rows(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "e1", "Zanzibarquokka dashboards please")
    target = engine.record_record(project, "requirement", "Zanzibarquokka", [event])["record_id"]
    knowledge.forget(engine, project, target)
    with engine.connect(project) as db:  # e.g. a store written while the triggers were absent
        db.execute("INSERT INTO records_fts VALUES(?,'Zanzibarquokka','x')", (target,))
    result = knowledge.forget(engine, project, target)  # the retry path: physical removal only
    assert result["physical_removal_complete"] is True
    assert _fts_ids(engine, project, "zanzibarquokka") == []


def test_reset_shown_follows_the_session_start_source(tmp_path):
    engine, project, _ = make_engine(tmp_path)

    def shown(session):
        return retrieval.shown_locators(engine, project, "codex", session)

    retrieval.mark_shown(engine, project, "codex", "s", ["fetch:a", "fetch:b"])
    retrieval.mark_shown(engine, project, "codex", "other", ["fetch:z"])
    retrieval.reset_shown(engine, project, "codex", "s", "resume")
    assert shown("s") == {"fetch:a", "fetch:b"}
    retrieval.reset_shown(engine, project, "codex", "child", "fork", parent_session="s")
    assert shown("child") == {"fetch:a", "fetch:b"}
    for source in ("startup", "clear", "compact"):
        retrieval.mark_shown(engine, project, "codex", "s", ["fetch:a"])
        retrieval.reset_shown(engine, project, "codex", "s", source)
        assert shown("s") == set()
    assert shown("other") == {"fetch:z"}


def test_shown_set_keys_sessions_like_other_session_state(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    secret_session = f"s-{FAKE_SECRET}"
    retrieval.mark_shown(engine, project, "codex", secret_session, ["fetch:a"])
    retrieval.reset_shown(engine, project, "codex", "child", "fork", parent_session=secret_session)
    assert retrieval.shown_locators(engine, project, "codex", secret_session) == {"fetch:a"}
    assert retrieval.shown_locators(engine, project, "codex", "child") == {"fetch:a"}
    with engine.connect(project) as db:
        stored = {row[0] for row in db.execute("SELECT session_id FROM shown_pointers")}
    assert FAKE_SECRET not in str(stored)
    assert stored == {"child", keyed(secret_session)}


@pytest.mark.parametrize("parent", [None, "", "s"])
def test_fork_without_a_distinct_parent_keeps_the_set(tmp_path, parent):
    engine, project, _ = make_engine(tmp_path)
    retrieval.mark_shown(engine, project, "codex", "s", ["fetch:a"])
    retrieval.mark_shown(engine, project, "codex", "p", ["fetch:p"])
    retrieval.reset_shown(engine, project, "codex", "s", "fork", parent_session=parent)
    assert retrieval.shown_locators(engine, project, "codex", "s") == {"fetch:a"}
    assert retrieval.shown_locators(engine, project, "codex", "p") == {"fetch:p"}


def _fts_rowids(engine, project):
    with engine.connect(project) as db:
        return dict(db.execute("SELECT record_id,rowid FROM records_fts").fetchall())


def test_records_fts_reindexes_only_when_title_or_body_change(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "e1", "Adopt pnpm workspaces")
    rid = engine.record_record(project, "decision", "Adopt pnpm workspaces", [event])["record_id"]
    # A later row, so a delete-and-reinsert of rid gets a new rowid (not a reused max+1).
    engine.record_record(project, "decision", "Keep the header sticky", [event])
    before = _fts_rowids(engine, project)
    with engine.connect(project) as db:  # same text written back, as a merge does
        db.execute("UPDATE records SET title=title,body=body WHERE record_id=?", (rid,))
    again = add_event(engine, project, "e2", "Adopt pnpm workspaces again")
    merged = engine.record_record(project, "decision", "Adopt pnpm workspaces", [again])
    assert merged["merged"] is True
    assert _fts_rowids(engine, project) == before
    with engine.connect(project) as db:
        db.execute("UPDATE records SET title='Adopt yarn workspaces' WHERE record_id=?", (rid,))
    assert _fts_rowids(engine, project)[rid] != before[rid]
    assert _fts_ids(engine, project, "yarn") == [rid]


def test_reset_shown_runs_from_the_session_start_hook(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    engine, project, _ = make_engine(tmp_path)
    retrieval.mark_shown(engine, project, "codex", "parent", ["fetch:a"])
    retrieval.mark_shown(engine, project, "codex", "s", ["fetch:old"])

    def start(session, payload):
        output = hooks._session_start(engine, project, "codex", session, payload, [])
        assert "context reset" not in output.get("systemMessage", "")

    start("child", {"source": "fork", "parent_session_id": "parent"})
    assert retrieval.shown_locators(engine, project, "codex", "child") == {"fetch:a"}
    start("s", {"source": "resume"})
    assert retrieval.shown_locators(engine, project, "codex", "s") == {"fetch:old"}
    start("s", {"source": "clear"})
    assert retrieval.shown_locators(engine, project, "codex", "s") == set()


HEADER_RULES = [
    "violet on desktop",
    "teal on mobile",
    "contrast must pass AA",
    "tokens live in theme.css",
    "changes need design review",
    "dark mode uses slate",
    "hover state darkens ten percent",
    "focus ring uses amber",
    "print styles drop it entirely",
    "email templates copy it",
    "marketing site follows it",
    "docs site keeps legacy blue",
]
GRAPH = {
    "kind": "codebase",
    "project": {"gitCommitHash": "a" * 40},
    "nodes": [
        {
            "id": "fn:paint",
            "type": "function",
            "name": "paint_header_colour",
            "filePath": "src/ui/header.py",
            "lineRange": [10, 42],
            "summary": "Paints the header colour from the theme",
            "tags": [],
            "complexity": "simple",
        }
    ],
    "edges": [],
    "layers": [{"id": "ui", "name": "UI", "description": "", "nodeIds": ["fn:paint"]}],
}


def seed_rules(engine, project, count=None):
    event = add_event(engine, project, "rules", "Header colour rules were agreed in review")
    return [
        engine.record_record(project, "decision", f"Header colour: {rule}", [event], "confirmed")
        for rule in HEADER_RULES[:count]
    ]


def test_confirmed_decision_outranks_raw_event(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "e1", "We talked about the header colour scheme today")
    record = engine.record_record(
        project, "decision", "Header colour scheme is violet", [event], "confirmed"
    )
    items = retrieval.pointers(
        engine, project, "Which header colour scheme did we settle on?", "codex", "s"
    )
    assert items[0] == Pointer(
        "decision", "Header colour scheme is violet", "confirmed", f"fetch:{record['record_id']}"
    )
    assert items[1].locator == f"fetch:{event}"


def test_level_and_kind_boosts_order_records(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "e1", "Deploy notes for the header service")
    engine.record_record(project, "task", "Deploy target for the header service", [event])
    confirmed = engine.record_record(
        project, "decision", "Header service deploy target", [event], "confirmed"
    )
    items = retrieval.pointers(
        engine, project, "What is the header service deploy target now?", "codex", "s"
    )
    assert items[0].locator == f"fetch:{confirmed['record_id']}"


def test_rrf_interleaves_memory_docs_and_code(tmp_path):
    engine, project, root = make_engine(tmp_path)
    seed_rules(engine, project, 4)
    (root / "README.md").write_text(
        "# Demo\n\n## Header colour\n\nThe header colour comes from the theme.\n"
    )
    (root / ".ua").mkdir()
    (root / ".ua/knowledge-graph.json").write_text(json.dumps(GRAPH))
    assert retrieval.refresh_indexes(engine, project) == []
    ranked = retrieval.rank(
        engine, project, "Where does the header colour come from?", "codex", "s"
    )
    assert {item.pointer.kind for item in ranked[:3]} == {"decision", "doc", "function"}
    assert ranked[0].fused == pytest.approx(1 / (retrieval.RRF_K + 1))
    assert ranked[3].fused == pytest.approx(1 / (retrieval.RRF_K + 2))


def test_unrelated_or_weak_matches_inject_nothing(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    seed_rules(engine, project, 1)
    prompt = "Should the header gradient animation be slower?"
    assert (
        retrieval.pointers(
            engine, project, "Please refactor the payment retry queue worker", "codex", "s"
        )
        == []
    )
    assert retrieval.pointers(engine, project, prompt, "codex", "s") == []
    monkeypatch.setattr(retrieval, "MIN_ITEM_SCORE", 0.2)
    monkeypatch.setattr(retrieval, "MIN_BEST_SCORE", 0.9)
    assert retrieval.pointers(engine, project, prompt, "codex", "s") == []
    monkeypatch.setattr(retrieval, "MIN_BEST_SCORE", 0.2)
    assert retrieval.pointers(engine, project, prompt, "codex", "s")


LONG_UNRELATED = (
    "Please update the quarterly budget spreadsheet, rebuild the vendor invoices, review the "
    "supplier contract renewals, reconcile payroll totals, schedule onboarding sessions, plan "
    "the warehouse inventory audit, and check the header colour in the settings file"
)
LONG_MATCHING = (
    "What did we decide about the quarterly header colour gradient animation staying violet "
    "for the brand theme, slower motion in the settings panel, and who approved it, plus any "
    "other notes?"
)


def seed_gate_event(engine, project):
    add_event(
        engine,
        project,
        "decision-1",
        "Decision: the quarterly header colour gradient animation stays violet because the "
        "brand theme demands slower motion in the settings panel file.",
        source="codex",
        session="other",
        role="assistant",
    )


def test_long_unrelated_prompt_with_incidental_overlap_injects_nothing(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    seed_gate_event(engine, project)
    terms = retrieval.query_terms(retrieval.pointer_query(LONG_UNRELATED))
    assert len(terms) >= 20
    body = "the quarterly header colour gradient animation stays violet settings file panel"
    assert retrieval.coverage(terms, body) < retrieval.MIN_ITEM_SCORE  # six or more words shared
    assert retrieval.pointers(engine, project, LONG_UNRELATED, "codex", "s") == []


def test_long_prompt_with_a_specific_matching_phrase_injects(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    seed_gate_event(engine, project)
    assert len(retrieval.query_terms(retrieval.pointer_query(LONG_MATCHING))) >= 15
    assert retrieval.pointers(engine, project, LONG_MATCHING, "codex", "s")


def test_short_exact_matches_still_inject(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    seed_gate_event(engine, project)
    assert retrieval.pointers(engine, project, "violet header colour theme", "codex", "s")


def test_pointers_are_capped_and_shown_once_per_session(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    seed_rules(engine, project)
    prompt = "What did we decide about the header colour rules?"
    first = retrieval.pointers(engine, project, prompt, "codex", "s")
    second = retrieval.pointers(engine, project, prompt, "codex", "s")
    assert len(first) == retrieval.POINTER_LIMIT and len(second) == retrieval.POINTER_LIMIT
    assert not set(first) & set(second)
    assert retrieval.pointers(engine, project, prompt, "codex", "s2") == first
    retrieval.reset_shown(engine, project, "codex", "s", "startup")
    assert retrieval.pointers(engine, project, prompt, "codex", "s") == first


def test_current_session_and_prompt_events_are_not_pointed_at(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    add_event(
        engine,
        project,
        "m",
        "header colour is violet",
        source="codex",
        session="s",
        role="assistant",
    )
    add_event(
        engine, project, "prompt:t:1", "header colour question here", source="codex", session="x"
    )
    prompt = "What is the header colour right now?"
    assert retrieval.pointers(engine, project, prompt, "codex", "s") == []
    assert len(retrieval.pointers(engine, project, prompt, "codex", "other")) == 1


def test_pointers_respect_the_active_space(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    seed_rules(engine, project, 1)
    prompt = "What did we decide about the header colour rules?"
    personal = spaces.make_space("personal", "personal", tmp_path / "Work" / "Personal")
    acme = spaces.make_space("acme", "company", tmp_path / "Work" / "Acme")
    monkeypatch.setattr(spaces, "pinned_space", lambda *_args: None)
    monkeypatch.setattr(spaces, "space_for_path", lambda _path: personal)
    monkeypatch.setattr(
        retrieval,
        "space_projects",
        lambda _engine, space, rows=None: {project} if space == personal else set(),
    )
    assert retrieval.pointers(engine, project, prompt, "codex", "s")
    # A pin is only consulted while walls exist (no walls: nothing is ever pinned).
    monkeypatch.setattr(wall_guard, "walls_exist", lambda: True)
    monkeypatch.setattr(spaces, "pinned_space", lambda *_args: acme)
    assert retrieval.pointers(engine, project, prompt, "codex", "s2") == []

    def broken(*_args):
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(spaces, "pinned_space", broken)
    notes: list[str] = []
    assert retrieval.pointers(engine, project, prompt, "codex", "s3", notes=notes) == []
    assert notes == [retrieval.SPACE_UNAVAILABLE]


def test_fetch_evidence_accepts_record_ids(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    record = seed_rules(engine, project, 1)[0]
    packet = engine.fetch_evidence(project, [record["record_id"]])
    assert packet["evidence"][0]["title"] == "Header colour: violet on desktop"


WALL_PROMPT = "Where does the header colour come from?"


def _seed_everything(engine, project, root):
    """A record, a doc heading and a code-graph node that all match WALL_PROMPT."""
    seed_rules(engine, project, 1)
    (root / "README.md").write_text(
        "# Demo\n\n## Header colour\n\nThe header colour comes from the theme.\n"
    )
    (root / ".ua").mkdir()
    (root / ".ua/knowledge-graph.json").write_text(json.dumps(GRAPH))
    assert retrieval.refresh_indexes(engine, project) == []


@pytest.fixture
def walled(engine, work_spaces):
    roots = {"acme": work_spaces.acme / "repo", "mine": work_spaces.personal / "repo"}
    ids = {name: engine.register(root)["project_id"] for name, root in roots.items()}
    for name, root in roots.items():
        _seed_everything(engine, ids[name], root)
    spaces.pin_space(None, None, "codex", "company", str(roots["acme"]))
    spaces.pin_space(None, None, "codex", "private", str(roots["mine"]))
    return engine, ids, roots


@pytest.mark.parametrize(
    ("session", "own", "other"), [("company", "acme", "mine"), ("private", "mine", "acme")]
)
def test_a_pinned_session_never_sees_another_spaces_pointers(
    walled, monkeypatch, session, own, other
):
    engine, ids, roots = walled
    # The pin decides, not the working directory: sitting in the other space changes nothing.
    monkeypatch.chdir(roots[other])
    assert retrieval.rank(engine, ids[other], WALL_PROMPT, "codex", session) == []
    assert retrieval.pointers(engine, ids[other], WALL_PROMPT, "codex", session) == []
    kinds = {
        item.pointer.kind
        for item in retrieval.rank(engine, ids[own], WALL_PROMPT, "codex", session)
    }
    assert {"decision", "doc", "function"} <= kinds
    assert retrieval.pointers(engine, ids[own], WALL_PROMPT, "codex", session)


def test_an_active_engine_space_also_walls_pointers(walled):
    engine, ids, roots = walled
    engine.space = spaces.space_for_path(roots["acme"])
    # Even a session pinned to personal gets nothing through an engine scoped to Acme.
    assert retrieval.pointers(engine, ids["mine"], WALL_PROMPT, "codex", "private") == []


def test_fetch_evidence_by_record_id_keeps_the_space_wall(walled):
    engine, ids, roots = walled
    with engine.connect(ids["mine"]) as db:
        personal_record = db.execute("SELECT record_id FROM records").fetchone()[0]
    engine.space = spaces.space_for_path(roots["acme"])
    # A personal record id asked of the Acme project is unknown there.
    assert engine.fetch_evidence(ids["acme"], [personal_record])["evidence"] == []
    with pytest.raises(ValueError, match="Unknown project ID"):
        engine.fetch_evidence(ids["mine"], [personal_record])


def _quarantined_event(engine, project, monkeypatch, body):
    """An event whose secret survived redaction, so ingest quarantines it."""

    with monkeypatch.context() as patch:
        patch.setattr(ingest, "redact_secrets", lambda text: text)
        leak = add_event(engine, project, "leak", body + " " + "AKIA" + "Q7ZK3MNB8YVHT2LP")
    with engine.connect(project) as db:
        assert db.execute("SELECT quarantined FROM events WHERE event_id=?", (leak,)).fetchone()[0]
    return leak


def test_fetch_evidence_drops_quarantined_forged_and_closed_ids(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    leak = _quarantined_event(engine, project, monkeypatch, "deploy key")
    closed, kept = seed_rules(engine, project, 2)
    with engine.connect(project) as db:
        db.execute(
            "UPDATE records SET valid_to=datetime('now') WHERE record_id=?",
            (closed["record_id"],),
        )
    forged = "00000000-0000-0000-0000-000000000000"
    packet = engine.fetch_evidence(
        project, [leak, forged, "' OR 1=1 --", closed["record_id"], kept["record_id"]]
    )
    assert [row.get("record_id") for row in packet["evidence"]] == [kept["record_id"]]


def test_closed_records_and_their_only_evidence_are_never_pointed_at(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "old", "The header colour palette was orange")
    record = engine.record_record(
        project, "decision", "Header colour palette is orange", [event], "confirmed"
    )
    prompt = "What is the header colour palette?"
    assert {
        item.pointer.locator for item in retrieval.rank(engine, project, prompt, "codex", "s")
    } == {
        f"fetch:{record['record_id']}",
        f"fetch:{event}",
    }
    with engine.connect(project) as db:
        db.execute(
            "UPDATE records SET status='retracted' WHERE record_id=?", (record["record_id"],)
        )
    assert retrieval.rank(engine, project, prompt, "codex", "s") == []


def test_only_the_latest_revision_of_an_event_is_pointed_at(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    old = add_event(engine, project, "edit", "The header palette is orange")
    new = add_event(engine, project, "edit", "The header palette is violet")
    assert old != new
    found = retrieval.rank(engine, project, "Which header palette now?", "codex", "s")
    assert [item.pointer.locator for item in found] == [f"fetch:{new}"]


def test_quarantined_events_are_never_pointed_at(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    _quarantined_event(engine, project, monkeypatch, "header palette key")
    with engine.connect(project) as db:
        # Even if an index row survived, the event itself is quarantined.
        db.execute(
            "INSERT INTO events_fts(event_id,body) SELECT event_id,'header palette key' "
            "FROM events WHERE quarantined=1"
        )
    assert retrieval.rank(engine, project, "What is the header palette key?", "codex", "s") == []


def _big_graph(min_bytes):
    nodes = []
    graph = dict(GRAPH, nodes=nodes)
    filler = "lorem ipsum dolor sit amet " * 8
    while len(json.dumps(graph)) <= min_bytes:
        index = len(nodes)
        nodes.extend(
            {
                "id": f"fn:{index + offset}",
                "type": "function",
                "name": f"helper_{index + offset}",
                "filePath": f"src/mod_{index + offset}.py",
                "summary": filler,
            }
            for offset in range(500)
        )
    nodes.append(GRAPH["nodes"][0])
    return graph


def test_a_large_changed_graph_is_deferred_off_the_prompt_path(tmp_path, monkeypatch):
    engine, project, root = make_engine(tmp_path)
    seed_rules(engine, project, 1)
    (root / ".ua").mkdir()
    (root / ".ua/knowledge-graph.json").write_text(
        json.dumps(_big_graph(retrieval.PROMPT_GRAPH_BYTES))
    )
    parsed = []
    real_load = code_graph.load
    monkeypatch.setattr(code_graph, "load", lambda *args: parsed.append(1) or real_load(*args))
    found = retrieval.pointers(engine, project, WALL_PROMPT, "codex", "s")
    assert parsed == []  # the graph was never parsed on the prompt path
    assert [pointer.kind for pointer in found] == ["decision", "event"]
    # Off the prompt path the full refresh indexes it; the prompt path then just stats it.
    assert retrieval.refresh_indexes(engine, project) == []
    assert parsed == [1]
    kinds = {
        item.pointer.kind for item in retrieval.rank(engine, project, WALL_PROMPT, "codex", "t")
    }
    assert "function" in kinds
    assert retrieval.refresh_indexes(engine, project, retrieval.PROMPT_GRAPH_BYTES) == []
    assert parsed == [1]


def test_prompt_path_refresh_warns_when_the_graph_is_deferred(tmp_path, monkeypatch):
    engine, project, root = make_engine(tmp_path)
    (root / ".ua").mkdir()
    (root / ".ua/knowledge-graph.json").write_text(json.dumps(GRAPH))
    monkeypatch.setattr(retrieval, "PROMPT_GRAPH_BYTES", 10)
    warnings = retrieval.refresh_indexes(engine, project, retrieval.PROMPT_GRAPH_BYTES)
    assert warnings == ["code graph index deferred: graph over 10 bytes changed"]


def test_prompt_path_refresh_defers_when_the_graph_size_cannot_be_read(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)

    def unreadable(*_args):
        raise OSError("stat failed")

    monkeypatch.setattr(retrieval, "_graph_deferred", unreadable)
    warnings = retrieval.refresh_indexes(engine, project, retrieval.PROMPT_GRAPH_BYTES)
    assert warnings == ["code graph index deferred: graph size could not be read"]


def test_pointers_report_refresh_warnings_through_notes(tmp_path, monkeypatch):
    engine, project, root = make_engine(tmp_path)
    seed_rules(engine, project, 1)
    (root / ".ua").mkdir()
    (root / ".ua/knowledge-graph.json").write_text(json.dumps(GRAPH))
    monkeypatch.setattr(retrieval, "PROMPT_GRAPH_BYTES", 10)
    notes: list[str] = []
    assert retrieval.pointers(engine, project, WALL_PROMPT, "codex", "s", notes=notes)
    assert notes == ["code graph index deferred: graph over 10 bytes changed"]
    # Without a list nothing is reported and nothing breaks.
    assert retrieval.pointers(engine, project, WALL_PROMPT, "codex", "s2")


def test_no_graph_over_the_cap_is_parsed_even_through_the_fallback(tmp_path, monkeypatch):
    engine, project, root = make_engine(tmp_path)
    seed_rules(engine, project, 1)
    (root / ".ua").mkdir()
    (root / ".ua/knowledge-graph.json").write_text(json.dumps(_big_graph(4096)))
    # The legacy directory exists, so its (small, invalid) graph is preferred and fails to load.
    (root / ".understand-anything").mkdir()
    (root / ".understand-anything/knowledge-graph.json").write_text("{not json")
    monkeypatch.setattr(retrieval, "PROMPT_GRAPH_BYTES", 2048)
    sizes = []
    real_load = code_graph.load

    def counted(path, *args):
        sizes.append(path.stat().st_size)
        return real_load(path, *args)

    monkeypatch.setattr(code_graph, "load", counted)
    notes: list[str] = []
    retrieval.pointers(engine, project, WALL_PROMPT, "codex", "s", notes=notes)
    assert all(size <= retrieval.PROMPT_GRAPH_BYTES for size in sizes)
    assert notes == ["code graph index deferred: graph over 2048 bytes changed"]
    assert retrieval.refresh_indexes(engine, project) == []  # uncapped: the fallback loads
    assert max(sizes) > retrieval.PROMPT_GRAPH_BYTES


def test_pointers_can_leave_marking_to_the_caller(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    seed_rules(engine, project, 1)
    first = retrieval.pointers(engine, project, WALL_PROMPT, "codex", "s", mark=False)
    assert first
    assert retrieval.shown_locators(engine, project, "codex", "s") == set()
    assert retrieval.pointers(engine, project, WALL_PROMPT, "codex", "s", mark=False) == first
    assert retrieval.pointers(engine, project, WALL_PROMPT, "codex", "s") == first
    assert retrieval.shown_locators(engine, project, "codex", "s") == {
        pointer.locator for pointer in first
    }


def test_fetch_evidence_hides_events_cited_only_by_closed_records(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    event = add_event(engine, project, "old", "The header palette was orange")
    old = add_event(engine, project, "edit", "Header draft one")
    newer = add_event(engine, project, "edit", "Header draft two")
    record = engine.record_record(project, "decision", "Header palette orange", [event])
    assert [r["event_id"] for r in engine.fetch_evidence(project, [event])["evidence"]] == [event]
    with engine.connect(project) as db:
        db.execute(
            "UPDATE records SET status='retracted' WHERE record_id=?", (record["record_id"],)
        )
    assert engine.fetch_evidence(project, [event])["evidence"] == []
    # An older revision fetched by ID stays available: it is redacted and not quarantined.
    fetched = engine.fetch_evidence(project, [old, newer])["evidence"]
    assert [row["event_id"] for row in fetched] == [old, newer]


def test_unpinned_session_gets_no_pointers_while_walls_exist(walled):
    engine, ids, _ = walled
    for project in ids.values():
        notes: list[str] = []
        assert retrieval.pointers(engine, project, WALL_PROMPT, "codex", "fresh", notes=notes) == []
        assert retrieval.rank(engine, project, WALL_PROMPT, "codex", "fresh") == []
        assert notes == [retrieval.SPACE_UNPINNED]


def test_without_walls_no_pin_store_is_created_or_read(tmp_path, monkeypatch):
    engine, project, _ = make_engine(tmp_path)
    seed_rules(engine, project, 1)

    def no_pins(*_args):
        raise AssertionError("pin store consulted without walls")

    monkeypatch.setattr(spaces, "pinned_space", no_pins)
    assert retrieval.pointers(engine, project, WALL_PROMPT, "codex", "s")
    assert not (spaces.state_path() / "spaces.sqlite").exists()


def test_a_sealed_pin_from_the_real_pin_store_gets_no_pointers(walled):
    from contextlib import closing

    engine, ids, _ = walled
    with closing(spaces._pins()) as db, db:
        db.execute(
            "INSERT INTO pins VALUES(?,?,?,datetime('now'))", ("codex", "damaged", "{not json")
        )
    assert spaces.pinned_space(engine, None, "codex", "damaged").id == spaces.PIN_CORRUPT
    for project in ids.values():
        notes: list[str] = []
        assert (
            retrieval.pointers(engine, project, WALL_PROMPT, "codex", "damaged", notes=notes) == []
        )
        assert notes == [retrieval.SPACE_SEALED]


def _noise_and_signal(engine, project):
    """One real memory event, plus a Stop continuation, injected context and a tool output that
    all mention the same word (final fix C5)."""
    word = "marmalade"
    kept = add_event(engine, project, "real", f"We chose {word} for the release name")
    noise = [
        add_event(engine, project, "verify", f"{models.VERIFY_CONTINUATION}fix {word} tests"),
        add_event(engine, project, "record", f"  {models.RECORD_CONTINUATION}{word} note"),
        add_event(engine, project, "extract", f"{models.EXTRACTION_CONTINUATION}{word}"),
        add_event(engine, project, "card", f"{models.CARD_START}startup) {word}"),
        add_event(engine, project, "tool", f"grep output: {word}", role="tool"),
    ]
    return word, kept, noise


def test_memory_list_skips_stop_continuations_and_injected_text(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    word, kept, noise = _noise_and_signal(engine, project)
    with engine.connect(project) as db:
        found = retrieval._memory_list(db, [word], "other", "other-session")
    locators = [pointer.locator for pointer, _ in found]
    assert any(kept in locator for locator in locators)
    assert not any(event in locator for event in noise for locator in locators)


def test_read_only_fallback_uses_the_same_memory_filter(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    word, kept, noise = _noise_and_signal(engine, project)
    evidence = {
        row["event_id"] for row in retrieval.read_only_search(engine, project, word)["evidence"]
    }
    assert kept in evidence
    assert evidence.isdisjoint(noise)


def test_code_graph_deferred_notice_is_shown_once_per_session(tmp_path, monkeypatch):
    """Final fix C7: the deferred-graph notice is not repeated on every prompt."""
    engine, project, _ = make_engine(tmp_path)
    add_event(engine, project, "real", "release planning notes for marmalade")
    notice = "code graph index deferred: graph over 1 bytes changed"
    monkeypatch.setattr(retrieval, "refresh_indexes", lambda *args, **kwargs: [notice])

    def notes_for(session):
        notes = []
        query = "marmalade release planning"
        retrieval.pointers(engine, project, query, "codex", session, notes=notes)
        return notes

    assert notice in notes_for("one")
    assert notice not in notes_for("one")
    assert notice in notes_for("two")
    retrieval.reset_shown(engine, project, "codex", "one", "compact")
    assert notice in notes_for("one")


def test_plain_search_context_is_unchanged(tmp_path):
    """Only the per-prompt paths filter: an explicit search still finds a tool output."""
    engine, project, _ = make_engine(tmp_path)
    word, _, noise = _noise_and_signal(engine, project)
    evidence = {
        row["event_id"] for row in retrieval.search_context(engine, project, word)["evidence"]
    }
    assert noise[-1] in evidence


def _agents_md_noise(engine, project, word):
    """Five captured AGENTS.md instruction blocks that all mention `word` (the 2026-12-12 live
    lookup returned five of these and nothing else)."""
    return [
        add_event(
            engine,
            project,
            f"agents-{index}",
            f"# AGENTS.md instructions for /repo\n\nAlways {word} the build. Rule {index}.",
            session=f"codex-{index}",
        )
        for index in range(5)
    ]


def test_agents_md_instruction_events_never_crowd_out_real_pointers(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    word = "quokka"
    noise = _agents_md_noise(engine, project, word)
    kept = add_event(engine, project, "real", f"We decided the {word} release ships Friday")
    record = engine.record_decision(
        project,
        title=f"Ship the {word} release on Friday",
        source_event_ids=[kept],
        status="proposed",
    )
    found = retrieval.pointers(engine, project, f"when does the {word} release ship", "x", "y")
    locators = [pointer.locator for pointer in found]
    assert f"fetch:{record['record_id']}" in locators
    assert f"fetch:{kept}" in locators
    assert not any(f"fetch:{event}" == locator for event in noise for locator in locators)


def test_agents_md_events_are_not_indexed_for_search(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    noise = _agents_md_noise(engine, project, "wombat")
    with engine.connect(project) as db:
        indexed = {row[0] for row in db.execute("SELECT event_id FROM events_fts")}
        stored = {row[0] for row in db.execute("SELECT event_id FROM events")}
    assert set(noise) <= stored  # kept for provenance
    assert indexed.isdisjoint(noise)
    assert engine.search_context(project, "wombat build")["evidence"] == []


def test_agents_md_events_already_indexed_by_an_old_store_are_still_filtered(tmp_path):
    engine, project, _ = make_engine(tmp_path)
    word = "numbat"
    noise = _agents_md_noise(engine, project, word)
    kept = add_event(engine, project, "real", f"The {word} cache lives in Redis")
    with engine.connect(project) as db:  # an older store indexed every event
        for event_id in noise:
            body = db.execute("SELECT body FROM events WHERE event_id=?", (event_id,)).fetchone()
            db.execute("INSERT INTO events_fts(event_id,body) VALUES(?,?)", (event_id, body[0]))
        found = retrieval._memory_list(db, [word], "other", "other-session")
    locators = [pointer.locator for pointer, _ in found]
    assert locators == [f"fetch:{kept}"]
