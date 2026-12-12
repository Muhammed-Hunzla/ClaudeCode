import json
import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from project_context import continuity, retrieval, session_log, spaces, verify_gate
from project_context.engine import Engine


def begin(engine, project, root, client="claude-code", session="s", turn="t1"):
    verify_gate.begin_turn(engine, project, client, session, turn, str(root))
    continuity.begin_turn(engine, project, client, session, str(root))


def today():
    return datetime.now(UTC).date()


def fake_secret():
    return "ghp_" + "aB3dE5gH7jK9mN1pQ3sT5vX7zA9cE1gI3kM5"  # built at runtime, never printed


def test_record_turn_logs_paths_branch_verify_and_resume(git_project, fake_spaces):
    engine, root, project = git_project
    begin(engine, project, root, client="codex")
    (root / "src" / "a.py").write_text("x = 9\n")
    session_log.record_turn(engine, project, "codex", "s", {}, "passed", True)
    row = session_log.last_turn(engine, project, "codex", "s")
    assert row["turn_id"] == "t1" and row["branch"] == "main" and row["space"] == "personal"
    assert row["project_id"] == project
    assert json.loads(row["changed_paths"]) == ["src/a.py"]
    assert row["verify_result"] == "passed" and row["resume_updated"] == 1


def test_the_same_turn_is_logged_once(git_project, fake_spaces):
    engine, root, project = git_project
    begin(engine, project, root)
    session_log.record_turn(engine, project, "claude-code", "s", {}, "failed", False)
    session_log.record_turn(engine, project, "claude-code", "s", {}, "passed", True)
    with engine.connect(project) as db:
        rows = db.execute("SELECT verify_result FROM session_log").fetchall()
    assert [row[0] for row in rows] == ["passed"]


def test_new_commits_are_logged(git_project, fake_spaces, git):
    engine, root, project = git_project
    begin(engine, project, root)
    (root / "src" / "a.py").write_text("x = 4\n")
    git(root, "commit", "-qam", "change")
    sha = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    session_log.record_turn(engine, project, "claude-code", "s", {}, None, False)
    row = session_log.last_turn(engine, project, "claude-code", "s")
    assert json.loads(row["new_commits"]) == [sha]
    assert json.loads(row["changed_paths"]) == ["src/a.py"]


def test_new_commits_survive_a_git_timeout(tmp_path, monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 3)

    monkeypatch.setattr(session_log.git_tools, "run", slow)
    assert session_log.new_commits(tmp_path, "abc") == []


def test_space_is_unknown_without_the_spaces_module(git_project, monkeypatch):
    engine, root, project = git_project
    monkeypatch.setitem(sys.modules, "project_context.spaces", None)
    begin(engine, project, root)
    session_log.record_turn(engine, project, "claude-code", "s", {}, None, False)
    assert session_log.last_turn(engine, project, "claude-code", "s")["space"] == "unknown"
    assert session_log.pinned(engine, project, "claude-code", "s") is None


def test_a_turn_without_git_is_logged(tmp_path, fake_spaces):
    engine = Engine(tmp_path / "registry")
    plain = tmp_path / "plain"
    plain.mkdir()
    project = engine.register(plain)["project_id"]
    session_log.record_turn(engine, project, "codex", "s", {"turn_id": "x"}, None, False)
    row = session_log.last_turn(engine, project, "codex", "s")
    assert row["turn_id"] == "x" and row["branch"] == "no-git"
    assert json.loads(row["changed_paths"]) == [] and row["head"] is None


def test_daily_note_regenerates_from_the_log(git_project, fake_spaces, write_resume):
    engine, root, project = git_project
    space, _ = fake_spaces
    begin(engine, project, root)
    (root / "src" / "a.py").write_text("x = 5\n")
    write_resume(root, extra={"Done": "- wrote the card"})
    continuity.check_stop(engine, project, "claude-code", "s", {})
    session_log.record_turn(engine, project, "claude-code", "s", {}, "passed", True)
    path = session_log.render_daily(engine, space, today())
    assert path == space.daily_dir / f"{today().isoformat()}.md"
    text = path.read_text()
    assert text.startswith(f"# {today().isoformat()} · personal")
    assert "verify passed" in text and "resume updated" in text and "src/a.py" in text
    assert "- proj · main:" in text and "  - wrote the card" in text
    begin(engine, project, root, turn="t2")
    session_log.record_turn(engine, project, "claude-code", "s", {}, "failed", False)
    again = session_log.render_daily(engine, space, today()).read_text()
    assert again.count("· claude-code ·") == 2 and "verify failed" in again


def test_daily_note_leaves_out_projects_of_other_spaces(git_project, fake_spaces, monkeypatch):
    engine, root, project = git_project
    space, _ = fake_spaces
    monkeypatch.setattr(retrieval, "space_projects", lambda engine, _space, rows=None: set())
    begin(engine, project, root)
    session_log.record_turn(engine, project, "claude-code", "s", {}, "passed", False)
    text = session_log.render_daily(engine, space, today()).read_text()
    assert "## Sessions\n- none" in text and "## Done\n- none recorded" in text


def test_a_session_identity_holding_a_secret_is_keyed_everywhere(git_project, fake_spaces):
    engine, root, project = git_project
    secret = fake_secret()
    begin(engine, project, root, session=secret)
    session_log.record_turn(engine, project, "claude-code", secret, {}, None, False)
    row = session_log.last_turn(engine, project, "claude-code", secret)
    assert row is not None and row["session_id"].startswith("redacted:")
    with engine.connect(project) as db:
        dump = "\n".join(db.iterdump())
    assert secret not in dump
    text = session_log.render_daily(engine, fake_spaces[0], today()).read_text()
    assert secret not in text


def test_secrets_in_resume_notes_and_paths_never_reach_the_log_or_note(
    git_project, fake_spaces, write_resume
):
    engine, root, project = git_project
    secret = fake_secret()
    begin(engine, project, root)
    (root / "src" / f"{secret}.py").write_text("x = 1\n")
    write_resume(root, extra={"Done": f"- rotated {secret}"})
    session_log.record_turn(engine, project, "claude-code", "s", {}, None, False)
    row = session_log.last_turn(engine, project, "claude-code", "s")
    assert secret not in json.dumps(row)
    text = session_log.render_daily(engine, fake_spaces[0], today()).read_text()
    assert secret not in text and "[REDACTED" in text


def two_spaces(tmp_path, monkeypatch):
    """Spaces `a` and `b`: a project belongs to the space whose folder holds its root."""
    a = spaces.make_space("a", "company", tmp_path / "Work" / "A")
    b = spaces.make_space("b", "company", tmp_path / "Work" / "B")

    def space_for_path(path):
        return a if str(path).startswith(str(tmp_path / "Work" / "A")) else b

    monkeypatch.setattr(spaces, "space_for_path", space_for_path)
    return a, b


def make_project(engine, base, name):
    root = (base / name).resolve()
    root.mkdir(parents=True)
    return root, engine.register(root)["project_id"]


def test_each_space_note_holds_only_its_own_projects_rows(tmp_path, monkeypatch):
    engine = Engine(tmp_path / "registry")
    a, b = two_spaces(tmp_path, monkeypatch)
    _, project_a = make_project(engine, tmp_path / "Work" / "A", "alpha")
    _, project_b = make_project(engine, tmp_path / "Work" / "B", "beta")
    pins = {"sa": a, "sb": b}
    monkeypatch.setattr(spaces, "pinned_space", lambda e, p, client, session: pins[session])
    session_log.record_turn(engine, project_a, "codex", "sa", {"turn_id": "1"}, "passed", False)
    session_log.record_turn(engine, project_b, "codex", "sb", {"turn_id": "1"}, "failed", False)
    note_a = session_log.render_daily(engine, a, today()).read_text()
    note_b = session_log.render_daily(engine, b, today()).read_text()
    assert "alpha" in note_a and "beta" not in note_a and "verify failed" not in note_a
    assert "beta" in note_b and "alpha" not in note_b and "verify passed" not in note_b


def test_a_row_pinned_to_another_space_stays_out_of_this_projects_note(tmp_path, monkeypatch):
    engine = Engine(tmp_path / "registry")
    a, b = two_spaces(tmp_path, monkeypatch)
    _, project_a = make_project(engine, tmp_path / "Work" / "A", "alpha")
    monkeypatch.setattr(spaces, "pinned_space", lambda e, p, client, session: b)
    session_log.record_turn(engine, project_a, "codex", "s", {"turn_id": "1"}, "passed", False)
    assert "alpha" not in session_log.render_daily(engine, a, today()).read_text()
    assert "alpha" not in session_log.render_daily(engine, b, today()).read_text()


def test_the_space_comes_from_the_pin_never_from_the_cwd(git_project, monkeypatch):
    engine, root, project = git_project
    monkeypatch.setattr(spaces, "pinned_space", lambda e, p, client, session: None)
    monkeypatch.setattr(
        spaces, "space_for_path", lambda path: spaces.make_space("x", "company", root)
    )
    assert session_log.space_id(engine, project, "claude-code", "s") == "unknown"


def test_an_invalid_pin_is_sealed_nothing_recorded_or_rendered(git_project, monkeypatch, tmp_path):
    engine, root, project = git_project
    sealed = spaces.make_space("invalid:pin-corrupt", "company", tmp_path / "state")
    monkeypatch.setattr(spaces, "pinned_space", lambda e, p, client, session: sealed)
    monkeypatch.setattr(
        spaces,
        "space_for_path",
        lambda path: spaces.make_space("personal", "personal", tmp_path / "P"),
    )
    begin(engine, project, root)
    session_log.record_turn(engine, project, "claude-code", "s", {}, "passed", True)
    assert session_log.last_turn(engine, project, "claude-code", "s") is None
    path = session_log.render_daily(engine, sealed, today())
    assert not path.exists() and not (tmp_path / "state").exists()


def test_the_daily_note_is_never_written_through_a_symlink_out_of_the_space(
    git_project, fake_spaces, tmp_path
):
    engine, root, project = git_project
    space, _ = fake_spaces
    outside = tmp_path / "outside"
    outside.mkdir()
    (space.root / "notes").parent.mkdir(parents=True, exist_ok=True)
    (space.root / "notes").symlink_to(outside, target_is_directory=True)
    begin(engine, project, root)
    session_log.record_turn(engine, project, "claude-code", "s", {}, None, False)
    try:
        session_log.render_daily(engine, space, today())
    except OSError:
        pass
    assert not list(Path(outside).rglob("*.md"))


# ---- fix round 1 ----


def test_record_turn_runs_every_git_call_with_the_short_hook_timeout(
    git_project, fake_spaces, monkeypatch
):
    engine, root, project = git_project
    begin(engine, project, root)
    (root / "src" / "a.py").write_text("x = 8\n")
    seen = []
    real = verify_gate._git

    def spy(path, *args, **kwargs):
        seen.append(kwargs.get("timeout"))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(verify_gate, "_git", spy)
    session_log.record_turn(engine, project, "claude-code", "s", {}, None, False)
    assert seen and set(seen) == {3}


def test_changed_paths_keeps_its_default_timeout(git_project, monkeypatch):
    engine, root, project = git_project
    begin(engine, project, root)
    seen = []
    real = verify_gate._git
    monkeypatch.setattr(
        verify_gate, "_git", lambda *a, **k: (seen.append(k.get("timeout")), real(*a, **k))[1]
    )
    verify_gate.changed_paths(root, verify_gate.turn_snapshot(engine, project, "claude-code", "s"))
    assert set(seen) == {None}


def test_a_git_timeout_in_the_record_check_does_not_fail_the_stop(
    git_project, fake_spaces, monkeypatch
):
    engine, root, project = git_project
    begin(engine, project, root)

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 3)

    monkeypatch.setattr(verify_gate, "changed_paths", slow)
    verdict = continuity.check_stop(engine, project, "claude-code", "s", {})
    assert verdict == {"systemMessage": "Record check skipped: git did not answer in time."}


def test_the_skipped_record_check_notice_joins_other_messages(
    git_project, fake_spaces, monkeypatch
):
    engine, root, project = git_project
    begin(engine, project, root)
    monkeypatch.setattr(continuity, "save_note", lambda *a, **k: (False, "a note notice"))

    def slow(*args, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr(verify_gate, "changed_paths", slow)
    verdict = continuity.check_stop(engine, project, "claude-code", "s", {})
    assert "decision" not in verdict
    assert verdict["systemMessage"].startswith("a note notice ")
    assert "Record check skipped" in verdict["systemMessage"] and "boom" not in str(verdict)


def test_a_session_log_table_without_updated_at_is_migrated(git_project, fake_spaces):
    engine, root, project = git_project
    with engine.connect(project) as db:
        db.execute(
            "CREATE TABLE session_log(client TEXT,session_id TEXT,turn_id TEXT,logged_at TEXT,"
            "space TEXT,project_id TEXT,branch TEXT,head TEXT,changed_paths TEXT,new_commits TEXT,"
            "verify_result TEXT,resume_updated INTEGER,PRIMARY KEY(client,session_id,turn_id))"
        )
        db.execute(
            "INSERT INTO session_log VALUES('c','old','t0','2026-01-01T00:00:00+00:00','personal',"
            "'p','main',NULL,'[]','[]',NULL,0)"
        )
    begin(engine, project, root)
    session_log.record_turn(engine, project, "claude-code", "s", {}, None, False)
    with engine.connect(project) as db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(session_log)")]
        old = db.execute("SELECT logged_at, updated_at FROM session_log WHERE turn_id='t0'")
        old = tuple(old.fetchone())
    assert "updated_at" in columns and old[0] == old[1]


def test_a_concurrent_migration_is_tolerated_and_other_errors_surface():
    class Db:
        def __init__(self, message):
            self.message = message

        def execute(self, sql, *args):
            if sql.startswith("PRAGMA"):
                return []
            if sql.startswith("ALTER"):
                raise sqlite3.OperationalError(self.message)
            return None

    session_log._table(Db("duplicate column name: updated_at"))
    try:
        session_log._table(Db("database is locked"))
    except sqlite3.OperationalError:
        return
    raise AssertionError("an unrelated OperationalError must propagate")


def multi_line_key():
    begin_line = "-----BEGIN " + "RSA PRIVATE" + " KEY-----"
    end_line = "-----END " + "RSA PRIVATE" + " KEY-----"
    body = [
        "MIIEowIBAAKCAQEA" + chr(65 + n) * 4 + "q7Zk3nXw9PdLmV2cRt8Yb5HsJfGuE1oIaN6" + str(n) * 8
        for n in range(4)
    ]
    return [begin_line, *body, end_line]


def test_a_multi_line_key_block_in_a_resume_note_never_reaches_the_note(
    git_project, fake_spaces, write_resume
):
    engine, root, project = git_project
    lines = multi_line_key()
    begin(engine, project, root)
    write_resume(root, extra={"Done": "- rotated the key\n" + "\n".join(lines)})
    session_log.record_turn(engine, project, "claude-code", "s", {}, None, False)
    text = session_log.render_daily(engine, fake_spaces[0], today()).read_text()
    assert "rotated the key" in text
    assert not [line for line in lines[1:-1] if line in text]


def test_a_non_git_project_with_two_stops_logs_one_row(tmp_path, fake_spaces):
    engine = Engine(tmp_path / "registry")
    plain = tmp_path / "plain"
    plain.mkdir()
    project = engine.register(plain)["project_id"]
    session_log.record_turn(engine, project, "codex", "s", {}, "failed", False)
    session_log.record_turn(engine, project, "codex", "s", {}, "passed", True)
    with engine.connect(project) as db:
        rows = db.execute("SELECT turn_id, verify_result FROM session_log").fetchall()
    assert [tuple(row) for row in rows] == [("-", "passed")]


def test_rows_and_done_lines_are_capped_with_a_more_line(
    git_project, fake_spaces, write_resume, monkeypatch
):
    engine, root, project = git_project
    monkeypatch.setattr(session_log, "MAX_ROWS_PER_DAY", 3)
    monkeypatch.setattr(session_log, "MAX_DONE_LINES", 3)
    for number in range(5):
        begin(engine, project, root, turn=f"t{number}")
        session_log.record_turn(engine, project, "claude-code", "s", {}, None, False)
    write_resume(root, extra={"Done": "\n".join(f"- item {n}" for n in range(6))})
    text = session_log.render_daily(engine, fake_spaces[0], today()).read_text()
    assert text.count("· claude-code ·") == 3 and "- +2 more" in text
    assert "item 1" in text and "item 2" not in text and "  +4 more" in text


def test_the_default_caps_are_two_hundred_and_sixty_four_kib():
    assert session_log.MAX_ROWS_PER_DAY == 200 and session_log.MAX_DONE_LINES == 200
    assert session_log.MAX_NOTE_BYTES == 64 * 1024


def test_only_the_first_64_kib_of_a_resume_note_is_read(git_project, fake_spaces, write_resume):
    engine, root, project = git_project
    begin(engine, project, root)
    write_resume(root, goal="x" * 70_000, extra={"Done": "- far past the cap"})
    text = session_log.render_daily(engine, fake_spaces[0], today()).read_text()
    assert "far past the cap" not in text


def test_an_unreadable_resume_note_is_skipped(git_project, fake_spaces, write_resume):
    engine, root, project = git_project
    begin(engine, project, root)
    note = write_resume(root, extra={"Done": "- hidden work"})
    note.chmod(0)
    try:
        if os.access(note, os.R_OK):  # running as a user that ignores modes
            return
        text = session_log.render_daily(engine, fake_spaces[0], today()).read_text()
    finally:
        note.chmod(0o600)
    assert "hidden work" not in text and "## Done\n- none recorded" in text


def test_an_empty_day_renders_the_empty_note(git_project, fake_spaces):
    engine, _, _ = git_project
    text = session_log.render_daily(engine, fake_spaces[0], today()).read_text()
    assert "## Sessions\n- none" in text and "## Done\n- none recorded" in text


def test_last_turn_picks_the_latest_of_two_rows_in_the_same_second(
    git_project, fake_spaces, monkeypatch
):
    engine, root, project = git_project
    monkeypatch.setattr(session_log, "_now", lambda: "2026-12-01T10:00:00.000000+00:00")
    for turn in ("t1", "t2"):
        begin(engine, project, root, turn=turn)
        session_log.record_turn(engine, project, "claude-code", "s", {}, None, False)
    assert session_log.last_turn(engine, project, "claude-code", "s")["turn_id"] == "t2"


def test_a_turn_stays_on_the_day_it_started_across_midnight(git_project, fake_spaces, monkeypatch):
    engine, root, project = git_project
    space, _ = fake_spaces
    clock = {"now": "2026-12-01T23:59:00.000000+00:00"}
    monkeypatch.setattr(session_log, "_now", lambda: clock["now"])
    begin(engine, project, root)
    session_log.record_turn(engine, project, "claude-code", "s", {}, "failed", False)
    clock["now"] = "2026-12-02T00:01:00.000000+00:00"
    session_log.record_turn(engine, project, "claude-code", "s", {}, "passed", True)
    first = session_log.render_daily(engine, space, datetime(2026, 12, 1).date()).read_text()
    second = session_log.render_daily(engine, space, datetime(2026, 12, 2).date()).read_text()
    assert "verify passed" in first and "23:59Z" in first
    assert "· claude-code ·" not in second
    row = session_log.last_turn(engine, project, "claude-code", "s")
    assert row["logged_at"].startswith("2026-12-01") and row["updated_at"].startswith("2026-12-02")


def test_unpinned_turns_are_counted_in_the_personal_note_only(
    git_project, fake_spaces, monkeypatch
):
    engine, root, project = git_project
    space, _ = fake_spaces
    monkeypatch.setattr(spaces, "pinned_space", lambda e, p, client, session: None)
    begin(engine, project, root)
    session_log.record_turn(engine, project, "claude-code", "s", {}, "passed", False)
    personal = session_log.render_daily(engine, space, today()).read_text()
    assert "- 1 unattributed turns" in personal and "verify passed" not in personal
    company = spaces.make_space("personal", "company", space.root)
    assert "unattributed" not in session_log.render_daily(engine, company, today()).read_text()


def test_the_daily_note_reads_member_stores_read_only(git_project, fake_spaces, monkeypatch):
    """Final fix C6: render_daily never opens a writable (creating, migrating) connection."""
    engine, root, project = git_project
    space, _ = fake_spaces
    begin(engine, project, root)
    session_log.record_turn(engine, project, "claude-code", "s", {}, "passed", False)

    def writable(*_args):
        raise AssertionError("render_daily opened a writable store")

    monkeypatch.setattr(engine, "connect", writable)
    text = session_log.render_daily(engine, space, today()).read_text()
    assert "verify passed" in text and "unavailable" not in text


def test_a_store_without_a_session_log_renders_no_rows(tmp_path, fake_spaces):
    engine = Engine(tmp_path / "registry")
    root = tmp_path / "fresh"
    root.mkdir()
    engine.register(root)
    text = session_log.render_daily(engine, fake_spaces[0], today()).read_text()
    assert "- none" in text and "unavailable" not in text


def test_the_daily_note_stops_reading_stores_past_its_deadline(git_project, fake_spaces):
    engine, root, project = git_project
    space, _ = fake_spaces
    begin(engine, project, root)
    session_log.record_turn(engine, project, "claude-code", "s", {}, "passed", False)
    text = session_log.render_daily(engine, space, today(), seconds=0).read_text()
    assert "not read (time limit)" in text and "verify passed" not in text
