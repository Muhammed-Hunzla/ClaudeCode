import contextlib
import gc
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest

from project_context import cli, dedupe, knowledge, storage
from project_context.engine import Engine
from project_context.extraction import claim_extraction, complete_extraction


@pytest.fixture
def store(tmp_path):
    engine = Engine(tmp_path / "registry")
    root = tmp_path / "project"
    root.mkdir()
    return engine, engine.register(root)["project_id"]


def evidence(engine, project, text="User said so", source_id="m1", role="user"):
    return engine.record_event(
        project,
        {"source": "codex", "session_id": "s", "source_id": source_id, "role": role, "body": text},
    )["event_id"]


def rows(engine, project, sql="SELECT * FROM records ORDER BY rowid", params=()):
    with engine.connect(project) as db:
        return [dict(row) for row in db.execute(sql, params)]


def _downgrade_to_v3(path):
    with sqlite3.connect(path) as db:
        for index in ("records_content_key", "records_current_subject", "records_kind_current"):
            db.execute(f"DROP INDEX IF EXISTS {index}")
        for column in ("content_key", "subject_key", "valid_from", "valid_to"):
            db.execute(f"ALTER TABLE records DROP COLUMN {column}")
        db.execute("ALTER TABLE events DROP COLUMN quarantined")
        db.execute("DROP TABLE IF EXISTS forget_log")
        db.execute("DELETE FROM metadata WHERE key='migration_v4'")
        db.execute("DELETE FROM schema_migrations WHERE version>3")
        db.execute("INSERT OR IGNORE INTO schema_migrations VALUES(3,datetime('now'))")


def _insert_v3(path, records):
    with sqlite3.connect(path) as db:
        for rid, body, status, cited, created in records:
            db.execute(
                "INSERT INTO records(record_id,kind,title,body,status,source_event_ids,"
                "created_at,metadata) VALUES(?,?,?,?,?,?,?,?)",
                (rid, "decision", body, body, status, cited, created, "{}"),
            )


def snapshot(path):
    """Every schema object and every row of every table: 'unchanged' means equal snapshots."""
    with contextlib.closing(sqlite3.connect(path)) as db:
        schema = db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()
        tables = [name for kind, name, _ in schema if kind == "table"]
        data = {
            name: sorted(map(repr, db.execute(f'SELECT * FROM "{name}"')))
            for name in tables
            if not name.startswith("sqlite_")
        }
    return schema, data


def _v3_store_with_duplicates(e, p):
    first, second = evidence(e, p, "one", "a"), evidence(e, p, "two", "b")
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    _downgrade_to_v3(path)
    _insert_v3(
        path,
        [
            ("r1", "Use SQLite.", "proposed", json.dumps([first]), "2026-01-01T00:00:00+00:00"),
            ("r2", "use  sqlite", "confirmed", json.dumps([second]), "2026-01-02T00:00:00+00:00"),
            ("r3", "Other", "proposed", json.dumps([first]), "2026-01-03T00:00:00+00:00"),
        ],
    )
    return path


def test_v4_migration_backs_up_backfills_and_merges_duplicates(store):
    e, p = store
    first, second = evidence(e, p, "one", "a"), evidence(e, p, "two", "b")
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    _downgrade_to_v3(path)
    with sqlite3.connect(path) as db:
        for day, (rid, body, status, cited) in enumerate(
            (
                ("r1", "Use SQLite.", "proposed", [first]),
                ("r2", "use  sqlite", "confirmed", [second]),
                ("r3", "Old choice", "superseded", [first]),
            ),
            start=1,
        ):
            db.execute(
                "INSERT INTO records(record_id,kind,title,body,status,source_event_ids,"
                "created_at,metadata) VALUES(?,?,?,?,?,?,?,?)",
                (
                    rid,
                    "decision",
                    body,
                    body,
                    status,
                    json.dumps(cited),
                    f"2026-01-0{day}T00:00:00+00:00",
                    "{}",
                ),
            )
    got = {row["record_id"]: row for row in rows(e, p)}
    assert path.with_suffix(f".pre-v{storage.SCHEMA_VERSION}.sqlite").exists()
    assert got["r1"]["valid_to"] is None
    assert got["r1"]["status"] == "confirmed"
    assert json.loads(got["r1"]["source_event_ids"]) == [first, second]
    assert got["r2"]["status"] == "superseded"
    assert got["r2"]["superseded_by"] == "r1"
    assert got["r2"]["valid_to"] == "2026-01-02T00:00:00+00:00"
    assert got["r3"]["valid_to"] == "2026-01-03T00:00:00+00:00"
    assert got["r1"]["content_key"] == got["r2"]["content_key"]
    with e.connect(p) as db:
        version = db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        assert version == storage.SCHEMA_VERSION
        assert "quarantined" in {row[1] for row in db.execute("PRAGMA table_info(events)")}
    assert rows(e, p) == list(got.values())


def test_v4_indexes_allow_one_current_row_per_key_and_subject(store):
    e, p = store
    cited = json.dumps([evidence(e, p)])
    insert = (
        "INSERT INTO records(record_id,kind,body,status,source_event_ids,content_key,subject_key)"
        " VALUES(?,?,?,?,?,?,?)"
    )
    with e.connect(p) as db:
        db.execute(insert, ("a", "decision", "x", "proposed", cited, "k1", "s1"))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(insert, ("b", "decision", "y", "proposed", cited, "k1", None))
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(insert, ("c", "decision", "z", "proposed", cited, "k2", "s1"))
        db.execute("UPDATE records SET valid_to='2026-01-01T00:00:00+00:00' WHERE record_id='a'")
        db.execute(insert, ("d", "decision", "x", "proposed", cited, "k1", "s1"))


def test_v4_backup_is_a_verified_pre_upgrade_copy_and_nothing_is_deleted(store):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    before = snapshot(path)
    with e.connect(p) as db:
        assert db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 3
        assert {row[1] for row in db.execute("PRAGMA table_list")} >= {"forget_log"}
    backup = path.with_suffix(f".pre-v{storage.SCHEMA_VERSION}.sqlite")
    assert snapshot(backup) == before
    assert backup.stat().st_mode & 0o777 == 0o600
    assert not list(path.parent.glob("*.partial"))


def test_v4_backup_failure_aborts_and_leaves_the_store_untouched(store):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    before = snapshot(path)
    path.with_suffix(f".pre-v{storage.SCHEMA_VERSION}.sqlite").mkdir()
    with pytest.raises(storage.MigrationError, match="(?i)backup"):
        e.connect(p)
    assert snapshot(path) == before


def test_v4_unverifiable_backup_aborts_and_is_not_kept(store, monkeypatch):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    before = snapshot(path)
    monkeypatch.setattr(storage, "_backup_matches", lambda source, target: False)
    with pytest.raises(storage.MigrationError, match="(?i)backup"):
        e.connect(p)
    assert snapshot(path) == before
    backup = path.with_suffix(f".pre-v{storage.SCHEMA_VERSION}.sqlite")
    assert not backup.exists()
    assert not list(path.parent.glob("*.partial"))


def test_v4_failure_mid_merge_rolls_back_everything(store, monkeypatch):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    before = snapshot(path)
    calls = []
    real = storage.content_key

    def failing(*args):
        calls.append(args)
        if len(calls) == 2:
            raise RuntimeError("injected merge failure")
        return real(*args)

    monkeypatch.setattr(storage, "content_key", failing)
    with pytest.raises(storage.MigrationError, match="rolled back") as caught:
        e.connect(p)
    assert "injected merge failure" in str(caught.value)
    assert snapshot(path) == before


def test_v4_failing_unique_index_rolls_back_everything(store, monkeypatch):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    before = snapshot(path)
    failing_index = "CREATE UNIQUE INDEX injected_unique ON records(kind)"
    monkeypatch.setattr(storage, "V4_INDEXES", (*storage.V4_INDEXES, failing_index))
    with pytest.raises(storage.MigrationError, match="UNIQUE"):
        e.connect(p)
    assert snapshot(path) == before
    monkeypatch.undo()
    with pytest.raises(storage.MigrationError, match="retried automatically"):
        e.connect(p)  # The failure marker holds off a retry...
    (path.parent / "migration-v4.failed.json").unlink()  # ...until removed by hand.
    with e.connect(p) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 4
    assert not (path.parent / "migration-v4.failed.json").exists()


def test_v4_existing_current_subject_conflict_fails_closed(store):
    """Cannot arise from a real v3 store (no subject_key column); a hand-made one is refused."""
    e, p = store
    cited = json.dumps([evidence(e, p)])
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    with sqlite3.connect(path) as db:
        for index in ("records_content_key", "records_current_subject", "records_kind_current"):
            db.execute(f"DROP INDEX {index}")
        db.execute("DELETE FROM schema_migrations WHERE version>3")
        db.execute("INSERT OR IGNORE INTO schema_migrations VALUES(3,datetime('now'))")
        for rid, body in (("a", "first text"), ("b", "second text")):
            db.execute(
                "INSERT INTO records(record_id,kind,body,status,source_event_ids,subject_key) "
                "VALUES(?,?,?,?,?,?)",
                (rid, "decision", body, "proposed", cited, "same-subject"),
            )
    before = snapshot(path)
    with pytest.raises(storage.MigrationError, match="UNIQUE"):
        e.connect(p)
    assert snapshot(path) == before


def test_v4_edge_rows_are_kept_and_reported(store):
    e, p = store
    good = json.dumps([evidence(e, p)])
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    _downgrade_to_v3(path)
    t = "2026-01-0{}T00:00:00+00:00".format
    _insert_v3(
        path,
        [
            ("empty1", "", "proposed", good, t(1)),
            ("empty2", "  ...  ", "proposed", good, t(2)),
            ("bad1", "Same words", "proposed", "{not json", t(3)),
            ("bad2", "Same words", "confirmed", json.dumps({"a": 1}), t(4)),
            ("ok1", "Same words", "proposed", good, t(5)),
            ("bad3", "same words", "confirmed", json.dumps([1, {"x": 2}]), t(6)),
        ],
    )
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO records(record_id,kind,body,status,source_event_ids) VALUES(?,?,?,?,?)",
            ("nulltime", "decision", "Null time", "proposed", good),
        )
    before = {row[0]: row for row in sqlite3.connect(path).execute("SELECT * FROM records")}
    got = {row["record_id"]: row for row in rows(e, p)}
    assert set(got) == set(before)
    for rid in ("empty1", "empty2", "bad1", "bad2", "bad3"):
        assert got[rid]["content_key"] is None
        assert got[rid]["valid_to"] is None
        assert tuple(got[rid].values())[: len(before[rid])] == before[rid]
    assert got["ok1"]["content_key"] is not None and got["ok1"]["status"] == "proposed"
    assert got["nulltime"]["valid_from"] is not None
    with e.connect(p) as db:
        report = json.loads(
            db.execute("SELECT value FROM metadata WHERE key='migration_v4'").fetchone()[0]
        )
    assert report["merged"] == []
    assert {(item["record_id"], item["reason"]) for item in report["skipped"]} == {
        ("empty1", "empty_text"),
        ("empty2", "empty_text"),
        ("bad1", "malformed_evidence"),
        ("bad2", "malformed_evidence"),
        ("bad3", "malformed_evidence"),
    }


def test_v4_reconnect_changes_nothing(store):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    e.connect(p).close()
    backup = path.with_suffix(f".pre-v{storage.SCHEMA_VERSION}.sqlite")
    backup_state = (backup.stat().st_mtime_ns, snapshot(backup))
    migrated = snapshot(path)
    e.connect(p).close()
    e.connect(p).close()
    assert snapshot(path) == migrated
    assert (backup.stat().st_mtime_ns, snapshot(backup)) == backup_state


def test_fresh_store_needs_no_backup(store):
    e, p = store
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    assert not path.with_suffix(f".pre-v{storage.SCHEMA_VERSION}.sqlite").exists()


def test_v4_concurrent_connects_migrate_once(store):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    before = snapshot(path)
    root = e.project_root(p)
    script = (
        "import sys,time\n"
        "from pathlib import Path\n"
        "from project_context import storage\n"
        "time.sleep(max(0.0, float(sys.argv[2]) - time.time()))\n"
        "storage.connect(Path(sys.argv[1])).close()\n"
    )
    start = time.time() + 1.5
    procs = [
        subprocess.Popen([sys.executable, "-c", script, str(root), str(start)]) for _ in range(4)
    ]
    assert [proc.wait(timeout=60) for proc in procs] == [0, 0, 0, 0]
    backup = path.with_suffix(f".pre-v{storage.SCHEMA_VERSION}.sqlite")
    assert snapshot(backup) == before
    with contextlib.closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()[
            -1
        ] == (storage.SCHEMA_VERSION,)
        statuses = dict(db.execute("SELECT record_id,status FROM records"))
        report = json.loads(
            db.execute("SELECT value FROM metadata WHERE key='migration_v4'").fetchone()[0]
        )
    assert statuses == {"r1": "confirmed", "r2": "superseded", "r3": "proposed"}
    assert report["merged"] == [
        {
            "record_id": "r2",
            "merged_into": "r1",
            "previous_status": "confirmed",
            "keeper_previous_status": "proposed",
        }
    ]
    assert report["merged_count"] == 1 and report["truncated"] is False


MARKER = "migration-v4.failed.json"


def _counting(monkeypatch, name, state):
    """Wrap a storage function: count calls, and fail while state['fail'] is set."""
    calls = []
    real = getattr(storage, name)

    def wrapper(*args):
        calls.append(args)
        if state.get("fail"):
            raise RuntimeError("injected v4 failure")
        return real(*args)

    monkeypatch.setattr(storage, name, wrapper)
    return calls


def test_failed_migration_is_not_retried_on_every_connect(store, monkeypatch):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    before = snapshot(path)
    state = {"fail": True}
    backups = _counting(monkeypatch, "_write_verified_backup", {})
    attempts = _counting(monkeypatch, "_migrate_v4", state)
    with pytest.raises(storage.MigrationError, match="injected v4 failure"):
        e.connect(p)
    for _ in range(5):
        with pytest.raises(storage.MigrationError) as caught:
            e.connect(p)
        message = str(caught.value)
        assert "injected v4 failure" in message
        assert str(path.with_suffix(".pre-v4.sqlite")) in message
        assert "retried automatically after" in message
    assert (len(backups), len(attempts)) == (1, 1)
    marker = json.loads((path.parent / MARKER).read_text())
    assert {"cause", "at", "store_fingerprint"} <= set(marker)
    assert snapshot(path) == before


def test_failed_migration_retries_at_once_when_the_store_changes(store, monkeypatch):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    backups = _counting(monkeypatch, "_write_verified_backup", {})
    attempts = _counting(monkeypatch, "_migrate_v4", {"fail": True})
    with pytest.raises(storage.MigrationError):
        e.connect(p)
    _insert_v3(path, [("r9", "New", "proposed", "[]", "2026-02-01T00:00:00+00:00")])
    with pytest.raises(storage.MigrationError, match="rolled back"):
        e.connect(p)
    assert (len(backups), len(attempts)) == (2, 2)  # Changed store: a fresh backup too.


def test_failed_migration_retries_after_cooldown_reusing_the_backup(store, monkeypatch):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    before = snapshot(path)
    state = {"fail": True}
    backups = _counting(monkeypatch, "_write_verified_backup", {})
    attempts = _counting(monkeypatch, "_migrate_v4", state)
    with pytest.raises(storage.MigrationError):
        e.connect(p)
    marker_path = path.parent / MARKER
    marker = json.loads(marker_path.read_text())
    marker["at"] = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    marker_path.write_text(json.dumps(marker))
    state["fail"] = False
    with e.connect(p) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 4
    assert (len(backups), len(attempts)) == (1, 2)  # Verified backup reused, not re-copied.
    assert snapshot(path.with_suffix(".pre-v4.sqlite")) == before
    assert not marker_path.exists()


def test_lock_contention_is_not_recorded_as_a_failure(store, monkeypatch):
    e, p = store
    path = _v3_store_with_duplicates(e, p)

    def locked(db):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(storage, "_migrate_v4", locked)
    with pytest.raises(storage.MigrationError):
        e.connect(p)
    assert not (path.parent / MARKER).exists()


def test_doctor_surfaces_the_failed_upgrade(store, monkeypatch, capsys, tmp_path):
    from project_context import cli

    e, p = store
    path = _v3_store_with_duplicates(e, p)
    _counting(monkeypatch, "_migrate_v4", {"fail": True})
    with pytest.raises(storage.MigrationError):
        e.connect(p)
    # The doctor's exit code follows its health checks; scope them to one that passes here.
    doctor = ["doctor", p, "--check", "rule_budget", "--no-network"]
    assert cli.main(["--registry", str(tmp_path / "registry"), *doctor]) == 0
    result = json.loads(capsys.readouterr().out)
    failure = result["migration_failure"]
    assert "injected v4 failure" in failure["cause"]
    assert failure["backup"] == str(path.with_suffix(".pre-v4.sqlite"))
    assert failure["backup_exists"] is True and failure["active"] is True
    assert "injected v4 failure" in result["store_error"]


def _merge_case(e, p, records):
    cited = json.dumps([evidence(e, p)])
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    _downgrade_to_v3(path)
    _insert_v3(path, [(rid, body, status, cited, at) for rid, body, status, at in records])
    got = {row["record_id"]: row for row in rows(e, p)}
    with e.connect(p) as db:
        report = json.loads(
            db.execute("SELECT value FROM metadata WHERE key='migration_v4'").fetchone()[0]
        )
    return got, report


@pytest.mark.parametrize("disputed_first", [True, False])
def test_disputed_rows_are_never_merged(store, disputed_first):
    e, p = store
    t = "2026-01-0{}T00:00:00+00:00".format
    first, second = ("disputed", "proposed") if disputed_first else ("proposed", "disputed")
    got, report = _merge_case(
        e,
        p,
        [
            ("r1", "Use SQLite.", first, t(1)),
            ("r2", "use sqlite", second, t(2)),
            ("r3", "USE SQLITE", "confirmed", t(3)),
        ],
    )
    disputed, other = ("r1", "r2") if disputed_first else ("r2", "r1")
    assert got[disputed]["status"] == "disputed"
    assert got[disputed]["valid_to"] is None and got[disputed]["content_key"] is None
    assert got["r3"]["superseded_by"] == other
    assert got[other]["status"] == "confirmed" and got[other]["valid_to"] is None
    assert report["skipped"] == [{"record_id": disputed, "reason": "disputed"}]
    assert report["merged"] == [
        {
            "record_id": "r3",
            "merged_into": other,
            "previous_status": "confirmed",
            "keeper_previous_status": "proposed",
        }
    ]


def test_undated_row_never_wins_over_an_older_dated_row(store):
    e, p = store
    got, _ = _merge_case(
        e,
        p,
        [
            ("undated", "Use SQLite.", "proposed", None),
            ("dated", "use sqlite", "proposed", "2026-01-01T00:00:00+00:00"),
        ],
    )
    assert got["dated"]["valid_to"] is None
    assert got["undated"]["status"] == "superseded"
    assert got["undated"]["superseded_by"] == "dated"


def test_stale_partial_backups_are_removed_by_exact_pattern(store):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    folder = path.parent
    old = time.time() - 20 * 60
    names = {
        "stale": "memory.pre-v4.sqlite.abc123.partial",
        "fresh": "memory.pre-v4.sqlite.def456.partial",
        "no_middle": "memory.pre-v4.sqlite.partial",
        "other": "notes.abc.partial",
    }
    for name in names.values():
        (folder / name).write_text("x")
        os.utime(folder / name, (old, old))
    os.utime(folder / names["fresh"])
    (folder / "memory.pre-v4.sqlite.dir.partial").mkdir()
    os.utime(folder / "memory.pre-v4.sqlite.dir.partial", (old, old))
    e.connect(p).close()
    assert not (folder / names["stale"]).exists()
    for key in ("fresh", "no_middle", "other"):
        assert (folder / names[key]).exists()
    assert (folder / "memory.pre-v4.sqlite.dir.partial").is_dir()


def test_migration_report_is_capped(store, monkeypatch):
    assert storage.REPORT_ID_LIMIT == 200
    monkeypatch.setattr(storage, "REPORT_ID_LIMIT", 1)
    e, p = store
    t = "2026-01-0{}T00:00:00+00:00".format
    _, report = _merge_case(
        e,
        p,
        [
            ("k", "Same", "proposed", t(1)),
            ("d1", "same", "proposed", t(2)),
            ("d2", "SAME", "proposed", t(3)),
            ("e1", "", "proposed", t(4)),
            ("e2", "...", "proposed", t(5)),
        ],
    )
    assert (report["merged_count"], len(report["merged"])) == (2, 1)
    assert (report["skipped_count"], len(report["skipped"])) == (2, 1)
    assert report["truncated"] is True


def _connect_in_subprocess(root):
    script = "import sys\nfrom pathlib import Path\nfrom project_context import storage\n"
    script += "storage.connect(Path(sys.argv[1])).close()\n"
    subprocess.run([sys.executable, "-c", script, str(root)], check=True, timeout=60)


def test_backup_failure_after_a_concurrent_upgrade_leaves_no_marker(store, monkeypatch):
    """Reviewer's race: B upgrades while A's backup is running; A's backup then fails."""
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    root = e.project_root(p)

    def upgraded_elsewhere_then_disk_full(db, store_path):
        _connect_in_subprocess(root)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(storage, "_write_verified_backup", upgraded_elsewhere_then_disk_full)
    with pytest.raises(storage.MigrationError, match="No space left"):
        e.connect(p)
    assert not (path.parent / MARKER).exists()
    with e.connect(p) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 4


def _write_marker(path, at):
    marker = {
        "cause": "RuntimeError: earlier failure",
        "at": at.isoformat(),
        "store_fingerprint": storage._store_fingerprint(path),
        "backup_fingerprint": None,
        "schema_version": storage.SCHEMA_VERSION,
    }
    (path.parent / MARKER).write_text(json.dumps(marker))


def test_stale_marker_on_an_upgraded_store_is_cleared_without_blocking(store):
    e, p = store
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    _write_marker(path, datetime.now(UTC))
    fingerprint = storage._store_fingerprint(path)
    assert storage.migration_failure(e.project_root(p))["active"] is True
    with e.connect(p) as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 4
    assert not (path.parent / MARKER).exists()
    assert fingerprint == [fingerprint[0], None]  # The store had no WAL file before the probe.


def test_version_probe_is_read_only(store):
    e, p = store
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    before = (storage._store_fingerprint(path), sorted(path.parent.iterdir()))
    assert storage._stored_version(path) == storage.SCHEMA_VERSION
    assert (storage._store_fingerprint(path), sorted(path.parent.iterdir())) == before


def test_future_dated_marker_is_ignored_and_removed(store):
    e, p = store
    path = _v3_store_with_duplicates(e, p)
    # Finalise connections the helpers left open now: one finalised later (whenever the
    # collector runs) checkpoints the WAL and changes the store fingerprint mid-test.
    gc.collect()
    _write_marker(path, datetime.now(UTC) + timedelta(hours=1))
    assert storage.migration_failure(e.project_root(p)) is None
    assert not (path.parent / MARKER).exists()
    _write_marker(path, datetime.now(UTC) + timedelta(minutes=2))  # Within clock skew: valid.
    assert storage.migration_failure(e.project_root(p))["active"] is True
    _write_marker(path, datetime.now(UTC) + timedelta(hours=1))
    with e.connect(p) as db:  # Upgrades instead of failing fast.
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 4


BASE = (
    "The deployment pipeline runs the integration tests against the staging database "
    "every night before the release branch is cut"
)


def test_same_fact_twice_yields_one_row_with_both_evidence(store):
    e, p = store
    one, two = evidence(e, p, "first", "a"), evidence(e, p, "second", "b")
    a = e.record_record(p, "decision", "Use SQLite", [one], body="Use SQLite.")
    b = e.record_record(p, "decision", "Use sqlite", [two], body="  use   SQLite ")
    assert b["record_id"] == a["record_id"]
    assert b["merged"] and not a["merged"]
    assert b["source_event_ids"] == [one, two]
    assert len(rows(e, p)) == 1


def test_near_duplicate_merges_evidence_and_keeps_filled_fields(store):
    e, p = store
    one, two = evidence(e, p, "first", "a"), evidence(e, p, "second", "b")
    a = e.record_record(
        p, "finding", "Nightly pipeline", [one], body=BASE, metadata={"owner": "ci", "note": ""}
    )
    b = e.record_record(
        p,
        "finding",
        "Pipeline",
        [two],
        body=BASE + " today",
        metadata={"owner": "", "note": "filled"},
    )
    assert b["record_id"] == a["record_id"]
    assert b["body"] == BASE and b["title"] == "Nightly pipeline"
    meta = json.loads(b["metadata"])
    assert meta["owner"] == "ci" and meta["note"] == "filled"
    assert meta["provenance"][-1]["source_event_ids"] == [two]
    assert b["source_event_ids"] == [one, two]


def test_dissimilar_and_other_kind_facts_stay_separate(store):
    e, p = store
    ev = evidence(e, p)
    e.record_record(p, "finding", "Two", [ev], body="Invoice totals are rounded to two decimals")
    e.record_record(
        p, "finding", "Three", [ev], body="Invoice totals are rounded to three decimals"
    )
    e.record_record(
        p, "requirement", "Two", [ev], body="Invoice totals are rounded to two decimals"
    )
    assert len(rows(e, p)) == 3


def test_merge_upgrades_level_but_never_downgrades(store):
    e, p = store
    ev = evidence(e, p, "Use SQLite.", "q")
    first = e.record_record(p, "decision", "Use SQLite", [ev], "proposed", body="Use SQLite.")
    upgraded = e.record_record(p, "decision", "x", [ev], "confirmed", body="Use SQLite.")
    assert upgraded["status"] == "confirmed"
    again = e.record_record(p, "decision", "x", [ev], "proposed", body="Use SQLite.")
    assert again["record_id"] == first["record_id"] and again["status"] == "confirmed"


def _subject_fact(e, p, text, when, source_id):
    return e.record_record(
        p,
        "finding",
        text,
        [evidence(e, p, text, source_id)],
        body=text,
        subject_key="status:api",
        valid_from=when,
    )


def test_newer_subject_fact_closes_the_older(store):
    e, p = store
    green = _subject_fact(e, p, "API is green", "2026-01-01T00:00:00Z", "g")
    red = _subject_fact(e, p, "API is red", "2026-02-01T00:00:00+00:00", "r")
    old = rows(e, p, "SELECT * FROM records WHERE record_id=?", (green["record_id"],))[0]
    assert old["valid_to"] == "2026-02-01T00:00:00+00:00"
    assert old["superseded_by"] == red["record_id"]
    assert red["valid_to"] is None
    current = rows(
        e, p, "SELECT record_id FROM records WHERE subject_key='status:api' AND valid_to IS NULL"
    )
    assert [row["record_id"] for row in current] == [red["record_id"]]


def test_late_older_fact_is_stored_closed(store):
    e, p = store
    green = _subject_fact(e, p, "API is green", "2026-01-01T00:00:00Z", "g")
    red = _subject_fact(e, p, "API is red", "2026-02-01T00:00:00Z", "r")
    amber = _subject_fact(e, p, "API is amber", "2026-01-15T00:00:00Z", "a")
    assert amber["valid_to"] == "2026-02-01T00:00:00+00:00"
    by_id = {row["record_id"]: row for row in rows(e, p)}
    assert by_id[green["record_id"]]["valid_to"] == "2026-01-15T00:00:00+00:00"
    assert by_id[red["record_id"]]["valid_to"] is None


def test_valid_from_must_be_an_iso_time(store):
    e, p = store
    with pytest.raises(ValueError, match="valid_from"):
        e.record_record(
            p, "finding", "x", [evidence(e, p)], subject_key="status:x", valid_from="yesterday"
        )


# --- Task 22 hardening: integrity, legacy rows, concurrency and scale ---------------------


def _raw_record(e, p, record_id, body, status="proposed", *, key=True, cited=None, **columns):
    """Write a row directly, the way a v3 writer or an older migration left it."""
    values = {
        "record_id": record_id,
        "kind": "decision",
        "title": body,
        "body": body,
        "status": status,
        "source_event_ids": cited if cited is not None else json.dumps([evidence(e, p)]),
        "created_at": "2026-01-01T00:00:00+00:00",
        "metadata": "{}",
        "content_key": dedupe.content_key("decision", body) if key else None,
        **columns,
    }
    with e.connect(p) as db:
        db.execute(
            f"INSERT INTO records({','.join(values)}) VALUES({','.join('?' * len(values))})",
            tuple(values.values()),
        )


def _by_id(e, p):
    return {row["record_id"]: row for row in rows(e, p)}


def test_supersedes_closes_the_old_fact_and_keeps_it_as_history(store):
    e, p = store
    ev = evidence(e, p)
    old = e.record_record(p, "decision", "Use MySQL", [ev], body="Use MySQL.")
    new = e.record_record(
        p, "decision", "Use SQLite", [ev], body="Use SQLite.", supersedes=old["record_id"]
    )
    kept = _by_id(e, p)[old["record_id"]]
    assert kept["status"] == "superseded" and kept["superseded_by"] == new["record_id"]
    assert kept["valid_to"] == new["valid_from"] and kept["body"] == "Use MySQL."
    relation = rows(e, p, "SELECT source_id,target_id,kind FROM relations")
    assert relation == [
        {"source_id": new["record_id"], "target_id": old["record_id"], "kind": "supersedes"}
    ]
    # A newer subject fact is history too, never deleted.
    _subject_fact(e, p, "API is green", "2026-01-01T00:00:00Z", "g")
    _subject_fact(e, p, "API is red", "2026-02-01T00:00:00Z", "r")
    assert len(rows(e, p)) == 4
    assert len(rows(e, p, "SELECT * FROM relations WHERE kind='supersedes'")) == 2


def test_merge_never_removes_evidence_or_lowers_confirmed(store):
    e, p = store
    user = evidence(e, p, "Use SQLite.", "u")
    agent = evidence(e, p, "maybe", "a", role="assistant")
    first = e.record_record(p, "decision", "Use SQLite", [user], "confirmed", body="Use SQLite.")
    again = e.record_record(p, "decision", "Use SQLite", [agent], "proposed", body="use sqlite")
    assert again["record_id"] == first["record_id"]
    assert again["status"] == "confirmed"
    assert again["source_event_ids"] == [user, agent]
    third = e.record_record(p, "decision", "Use SQLite", [agent], "proposed", body="Use SQLite!")
    assert third["source_event_ids"] == [user, agent] and third["status"] == "confirmed"


def test_retracted_row_is_never_reopened_by_a_merge(store):
    e, p = store
    ev = evidence(e, p)
    # A retracted fact is stored closed, so it never holds the current content key.
    gone = e.record_record(p, "decision", "Use SQLite", [ev], "retracted", body="Use SQLite.")
    assert gone["valid_to"] == gone["valid_from"] and not gone["merged"]
    fresh = e.record_record(p, "decision", "Use SQLite", [ev], body="Use SQLite.")
    assert fresh["record_id"] != gone["record_id"] and not fresh["merged"]
    # A legacy retracted row left current and keyed (older code) is closed, not reopened.
    _raw_record(e, p, "legacy-retracted", "Use Postgres.", "retracted")
    new = e.record_record(p, "decision", "Use Postgres", [ev], "confirmed", body="Use Postgres.")
    got = _by_id(e, p)
    assert new["record_id"] != "legacy-retracted" and not new["merged"]
    assert got["legacy-retracted"]["status"] == "retracted"
    assert got["legacy-retracted"]["valid_to"] is not None
    assert got[gone["record_id"]]["status"] == "retracted"
    assert new["status"] == "confirmed"


def test_disputed_rows_never_absorb_or_get_merged_away(store):
    e, p = store
    ev = evidence(e, p)
    a = e.record_record(p, "decision", "Use SQLite", [ev], body="Use SQLite.")
    b = e.record_record(
        p, "decision", "Use Postgres", [ev], body="Use Postgres.", contradicts=a["record_id"]
    )
    got = _by_id(e, p)
    for rid in (a["record_id"], b["record_id"]):
        assert got[rid]["status"] == "disputed" and got[rid]["content_key"] is None
        assert got[rid]["valid_to"] is None
    # The same text again is a new fact; the dispute is left exactly as it was.
    again = e.record_record(
        p, "decision", "Use SQLite", [evidence(e, p, "x", "x")], body="Use SQLite."
    )
    assert not again["merged"] and again["record_id"] not in (a["record_id"], b["record_id"])
    after = _by_id(e, p)
    assert after[a["record_id"]] == got[a["record_id"]]
    # A legacy disputed row still holding a current key does not collide: it loses the key only.
    _raw_record(e, p, "legacy-disputed", "Use Redis.", "disputed")
    new = e.record_record(p, "decision", "Use Redis", [ev], body="Use Redis.")
    after = _by_id(e, p)
    assert new["record_id"] != "legacy-disputed" and not new["merged"]
    assert after["legacy-disputed"]["status"] == "disputed"
    assert after["legacy-disputed"]["content_key"] is None
    assert after["legacy-disputed"]["valid_to"] is None
    assert len(json.loads(after["legacy-disputed"]["source_event_ids"])) == 1


def test_unkeyed_row_from_an_older_writer_is_matched_and_keyed(store):
    e, p = store
    ev = evidence(e, p, "second", "b")
    _raw_record(e, p, "legacy", "Use SQLite.", key=False, valid_from=None)
    result = e.record_record(p, "decision", "use sqlite", [ev], body="use sqlite")
    assert result["record_id"] == "legacy" and result["merged"]
    assert result["content_key"] == dedupe.content_key("decision", "Use SQLite.")
    assert result["valid_from"] == "2026-01-01T00:00:00+00:00"
    assert ev in result["source_event_ids"] and len(result["source_event_ids"]) == 2
    assert len(rows(e, p)) == 1


def test_unkeyed_rows_with_bad_evidence_or_empty_text_are_left_alone(store):
    e, p = store
    ev = evidence(e, p)
    _raw_record(e, p, "bad-evidence", "Use SQLite.", key=False, cited="not json")
    _raw_record(e, p, "empty", "   ", key=False)
    result = e.record_record(p, "decision", "Use SQLite", [ev], body="Use SQLite.")
    blank = e.record_record(p, "decision", "Blank", [ev], body="   ")
    got = _by_id(e, p)
    assert not result["merged"] and not blank["merged"]
    assert got["bad-evidence"]["source_event_ids"] == "not json"
    assert got["bad-evidence"]["content_key"] is None
    assert blank["content_key"] is None  # Empty text is never keyed, as in the migration.
    assert len(got) == 4


def test_concurrent_writers_of_the_same_fact_end_with_one_current_row(store):
    e, p = store
    evs = [evidence(e, p, f"say {i}", f"c{i}") for i in range(2)]
    barrier = threading.Barrier(2)
    results, errors = [], []

    def save(ev):
        try:
            barrier.wait()
            results.append(e.record_record(p, "decision", "Use SQLite", [ev], body="Use SQLite."))
        except (sqlite3.Error, ValueError) as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(ev,)) for ev in evs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    current = rows(e, p, "SELECT * FROM records WHERE valid_to IS NULL")
    assert len(current) == 1 and len(rows(e, p)) == 1
    assert sorted(json.loads(current[0]["source_event_ids"])) == sorted(evs)
    assert sorted(r["merged"] for r in results) == [False, True]


def test_unique_index_race_is_merged_not_raised(store, monkeypatch):
    """A writer that missed the duplicate on lookup recovers from the unique index violation."""
    e, p = store
    one, two = evidence(e, p, "first", "a"), evidence(e, p, "second", "b")
    first = e.record_record(p, "decision", "Use SQLite", [one], body="Use SQLite.")
    real = knowledge._find_duplicate
    calls = []

    def blind_once(*args):
        calls.append(1)
        return None if len(calls) == 1 else real(*args)

    monkeypatch.setattr(knowledge, "_find_duplicate", blind_once)
    second = e.record_record(p, "decision", "Use SQLite", [two], body="Use SQLite.")
    assert len(calls) == 2
    assert second["record_id"] == first["record_id"] and second["merged"]
    assert second["source_event_ids"] == [one, two]
    assert len(rows(e, p)) == 1


def test_shared_connection_must_be_a_real_connection(store):
    e, p = store
    with pytest.raises(ValueError, match="connection"):
        e.record_record(p, "decision", "x", [evidence(e, p)], _db="not a connection")


def test_observed_level_is_reserved_for_hooks(store):
    e, p = store
    with pytest.raises(ValueError, match="observed"):
        e.record_record(p, "decision", "x", [evidence(e, p)], "observed")


def test_saving_stays_fast_on_a_50k_row_store(store):
    e, p = store
    cited = json.dumps([evidence(e, p)])
    rows_50k = []
    for i in range(50_000):
        body = f"Service {i} retries failed webhook deliveries {i % 97} times with backoff {i}"
        rows_50k.append(
            (
                f"r{i}",
                "finding",
                body,
                body,
                "proposed",
                cited,
                "2026-01-01T00:00:00+00:00",
                "{}",
                dedupe.content_key("finding", body),
                "2026-01-01T00:00:00+00:00",
            )
        )
    with e.connect(p) as db:
        db.executemany(
            "INSERT INTO records(record_id,kind,title,body,status,source_event_ids,created_at,"
            "metadata,content_key,valid_from) VALUES(?,?,?,?,?,?,?,?,?,?)",
            rows_50k,
        )
    ev = evidence(e, p, "new", "n")
    started = time.perf_counter()
    for i in range(20):
        e.record_record(
            p, "finding", "New", [ev], body=f"A brand new observation number {i} about queues"
        )
    per_save = (time.perf_counter() - started) / 20
    assert per_save < 0.25, f"{per_save * 1000:.1f} ms per save"


# --- Task 22 fix round 1 ------------------------------------------------------------------

MUST = (
    "Before every commit the agent must run the full integration test suite against the "
    "staging database and attach the report to the pull request"
)
MUST_NOT = MUST.replace("must run", "must not run")
TIMEOUT = (
    "The HTTP client timeout for the billing service is 30 seconds on every single retry attempt"
)


def test_fuzzy_merge_never_inverts_a_confirmed_fact(store):
    """Reviewer C1: 'must run' (proposed) and 'must not run' (confirmed) must stay apart."""
    e, p = store
    assert dedupe.similarity(MUST, MUST_NOT) >= dedupe.FUZZY_THRESHOLD
    ev = evidence(e, p, MUST_NOT, "u")
    a = e.record_record(p, "requirement", "Run", [ev], body=MUST)
    b = e.record_record(p, "requirement", "Do not run", [ev], "confirmed", body=MUST_NOT)
    assert not b["merged"] and b["record_id"] != a["record_id"]
    got = _by_id(e, p)
    assert got[a["record_id"]]["body"] == MUST and got[a["record_id"]]["status"] == "proposed"
    assert got[b["record_id"]]["body"] == MUST_NOT
    # Two proposed facts of opposite polarity stay apart too.
    c = e.record_record(p, "finding", "Run", [ev], body=MUST)
    d = e.record_record(p, "finding", "Do not run", [ev], body=MUST_NOT)
    assert not d["merged"] and d["record_id"] != c["record_id"]


def test_fuzzy_merge_never_inverts_through_complete_extraction(store):
    e, p = store
    evidence(e, p, MUST_NOT, "u")
    batch = claim_extraction(e, p, "codex", "s")
    chunk = batch["chunks"][0]["chunk_id"]
    records = [
        {
            "kind": "requirement",
            "title": "Run the suite",
            "body": MUST,
            "status": "proposed",
            "evidence": [{"chunk_id": chunk, "quote": "the agent must"}],
        },
        {
            "kind": "requirement",
            "title": "x",
            "body": MUST_NOT,
            "status": "confirmed",
            "evidence": [{"chunk_id": chunk, "quote": MUST_NOT}],
        },
    ]
    receipt = complete_extraction(
        e, p, "codex", "s", batch["batch_id"], batch["lease_token"], records, [], [], [chunk]
    )
    assert len(set(receipt["record_ids"])) == 2
    bodies = {row["body"]: row["status"] for row in rows(e, p)}
    assert bodies == {MUST: "proposed", MUST_NOT: "confirmed"}


def test_fuzzy_merge_never_joins_different_numbers(store):
    e, p = store
    ev = evidence(e, p)
    other = TIMEOUT.replace("30", "300")
    assert dedupe.similarity(TIMEOUT, other) >= dedupe.FUZZY_THRESHOLD
    a = e.record_record(p, "finding", "Timeout", [ev], body=TIMEOUT)
    b = e.record_record(p, "finding", "Timeout", [ev], body=other)
    assert not b["merged"] and a["record_id"] != b["record_id"]


def test_confirmed_facts_dedupe_only_by_exact_key(store):
    e, p = store
    ev = evidence(e, p, BASE, "u")
    a = e.record_record(p, "finding", "Pipeline", [ev], body=BASE)
    b = e.record_record(p, "finding", "Pipeline", [ev], "confirmed", body=BASE + " today")
    assert not b["merged"] and b["record_id"] != a["record_id"]
    # A proposed near-duplicate of a confirmed fact does not join it either.
    c = e.record_record(p, "finding", "Pipeline", [ev], body=BASE + " today!!")
    assert c["record_id"] == b["record_id"] and c["merged"]  # Exact key: same normalised text.
    d = e.record_record(p, "finding", "Pipeline", [ev], body=BASE + " every single time")
    assert not d["merged"] or d["record_id"] == a["record_id"]
    assert _by_id(e, p)[b["record_id"]]["status"] == "confirmed"
    exact = e.record_record(p, "finding", "Pipeline", [ev], "confirmed", body=BASE)
    assert exact["record_id"] == a["record_id"] and exact["status"] == "confirmed"


def test_fuzzy_merge_picks_the_most_similar_candidate(store):
    e, p = store
    best, lesser = BASE + " x", BASE + " every single time"
    assert dedupe.similarity(BASE, best) > dedupe.similarity(BASE, lesser)
    assert dedupe.similarity(BASE, lesser) >= dedupe.FUZZY_THRESHOLD
    _raw_record(e, p, "best", best)  # Older: a first-match scan (newest first) would miss it.
    _raw_record(e, p, "lesser", lesser)
    result = e.record_record(p, "decision", "x", [evidence(e, p, "n", "n")], body=BASE)
    assert result["merged"] and result["record_id"] == "best"


def test_out_of_order_subject_facts_form_one_unbroken_chain(store):
    e, p = store
    days = [f"2026-01-0{day}T00:00:00+00:00" for day in range(1, 7)]
    ids = {}
    for index in (3, 0, 5, 1, 4, 2):
        ids[index] = _subject_fact(e, p, f"API state {index}", days[index], f"s{index}")[
            "record_id"
        ]
    got = _by_id(e, p)
    for index in range(6):
        row = got[ids[index]]
        expected = ids[index + 1] if index < 5 else None
        assert row["superseded_by"] == expected, index
        assert row["valid_to"] == (days[index + 1] if index < 5 else None), index
    relations = rows(e, p, "SELECT source_id,target_id FROM relations WHERE kind='supersedes'")
    assert sorted((r["source_id"], r["target_id"]) for r in relations) == sorted(
        (ids[index + 1], ids[index]) for index in range(5)
    )
    current = rows(e, p, "SELECT record_id FROM records WHERE valid_to IS NULL")
    assert [row["record_id"] for row in current] == [ids[5]]


@pytest.mark.parametrize("argument", ["supersedes", "contradicts"])
def test_link_arguments_reject_a_body_another_current_fact_holds(store, argument, capsys):
    e, p = store
    ev = evidence(e, p)
    held = e.record_record(p, "decision", "Use SQLite", [ev], body="Use SQLite.")
    target = e.record_record(p, "decision", "Use MySQL", [ev], body="Use MySQL.")
    before = rows(e, p)
    with pytest.raises(ValueError, match=held["record_id"]):
        e.record_record(
            p, "decision", "Use SQLite", [ev], body="use sqlite", **{argument: target["record_id"]}
        )
    assert rows(e, p) == before
    payload = {
        "kind": "decision",
        "title": "Use SQLite",
        "source_event_ids": [ev],
        "body": "Use SQLite.",
        argument: target["record_id"],
    }
    capsys.readouterr()
    code = cli.main(["--registry", str(e.registry_dir), "knowledge", p, json.dumps(payload)])
    assert code == 1
    error = json.loads(capsys.readouterr().err)
    assert error["error"] == "ValueError" and held["record_id"] in error["message"]
    assert rows(e, p) == before


def test_contradiction_on_the_same_subject_keeps_newest_current(store):
    e, p = store
    green = _subject_fact(e, p, "API is green", "2026-01-01T00:00:00+00:00", "g")
    red = e.record_record(
        p,
        "finding",
        "API is red",
        [evidence(e, p, "red", "r")],
        body="API is red",
        subject_key="status:api",
        valid_from="2026-02-01T00:00:00+00:00",
        contradicts=green["record_id"],
    )
    got = _by_id(e, p)
    assert got[green["record_id"]]["status"] == got[red["record_id"]]["status"] == "disputed"
    assert got[green["record_id"]]["valid_to"] == red["valid_from"]
    assert got[green["record_id"]]["superseded_by"] == red["record_id"]
    assert got[red["record_id"]]["valid_to"] is None
    # An older contradicting fact is the one stored closed.
    amber = e.record_record(
        p,
        "finding",
        "API is amber",
        [evidence(e, p, "amber", "a")],
        body="API is amber",
        subject_key="status:api",
        valid_from="2026-01-15T00:00:00+00:00",
        contradicts=red["record_id"],
    )
    got = _by_id(e, p)
    assert amber["status"] == "disputed" and amber["superseded_by"] == red["record_id"]
    assert amber["valid_to"] == red["valid_from"]
    assert got[red["record_id"]]["valid_to"] is None
    current = rows(e, p, "SELECT record_id FROM records WHERE valid_to IS NULL")
    assert [row["record_id"] for row in current] == [red["record_id"]]


def test_contradiction_across_subjects_leaves_both_current(store):
    e, p = store
    ev = evidence(e, p)
    a = e.record_record(p, "finding", "A up", [ev], body="Service A is up", subject_key="a")
    b = e.record_record(
        p,
        "finding",
        "B down",
        [ev],
        body="Service B is down",
        subject_key="b",
        contradicts=a["record_id"],
    )
    got = _by_id(e, p)
    for rid in (a["record_id"], b["record_id"]):
        assert got[rid]["status"] == "disputed" and got[rid]["valid_to"] is None
        assert got[rid]["superseded_by"] is None


def test_non_list_provenance_is_preserved(store):
    e, p = store
    _raw_record(e, p, "legacy", "Use SQLite.", metadata=json.dumps({"provenance": "imported"}))
    merged = e.record_record(p, "decision", "x", [evidence(e, p, "n", "n")], body="Use SQLite.")
    meta = json.loads(merged["metadata"])
    assert meta["legacy_provenance"] == "imported"
    assert isinstance(meta["provenance"], list) and len(meta["provenance"]) == 1


def test_extraction_receipt_dedupes_merged_records_and_self_relations(store):
    e, p = store
    evidence(e, p, "Use SQLite.", "u")
    batch = claim_extraction(e, p, "codex", "s")
    chunk = batch["chunks"][0]["chunk_id"]
    ref = [{"chunk_id": chunk, "quote": "Use SQLite."}]
    records = [
        {
            "id": "r1",
            "kind": "decision",
            "title": "SQLite",
            "body": "Use SQLite.",
            "status": "proposed",
            "evidence": ref,
        },
        {
            "id": "r2",
            "kind": "decision",
            "title": "SQLite",
            "body": "use sqlite",
            "status": "proposed",
            "evidence": ref,
        },
    ]
    relations = [{"source_id": "r1", "target_id": "r2", "kind": "same_as", "evidence": ref}]
    receipt = complete_extraction(
        e, p, "codex", "s", batch["batch_id"], batch["lease_token"], records, [], relations, [chunk]
    )
    (record_id,) = receipt["record_ids"]
    assert receipt["relation_ids"] == []
    assert receipt["merged_self_relation"] == [
        {"source_id": "r1", "target_id": "r2", "record_id": record_id}
    ]
    assert rows(e, p, "SELECT * FROM relations") == []


_WRITER = """
import json, sys, time
from pathlib import Path
from project_context.engine import Engine
registry, project, job, gate = sys.argv[1:5]
job = json.loads(job)
Path(gate, f"ready-{job['n']}").touch()
deadline = time.time() + 60
while not Path(gate, "go").exists():
    if time.time() > deadline:
        raise SystemExit("barrier timeout")
    time.sleep(0.001)
kwargs = {"body": job["body"]}
if job.get("subject"):
    kwargs.update(subject_key=job["subject"], valid_from=job["when"])
result = Engine(Path(registry)).record_record(
    project, job["kind"], job["body"][:40], [job["event"]], **kwargs
)
print(json.dumps({"record_id": result["record_id"], "merged": result["merged"]}))
"""


def test_multi_process_writers_end_with_one_current_row_per_fact(store, tmp_path):
    e, p = store
    gate = tmp_path / "gate"
    gate.mkdir()
    jobs = []
    for body in ("Use SQLite.", "use sqlite", "USE SQLITE"):
        jobs.append({"kind": "decision", "body": body, "group": "exact"})
    for body in (BASE, BASE + " today", BASE):
        jobs.append({"kind": "finding", "body": body, "group": "fuzzy"})
    for day, state in ((1, "green"), (2, "red")):
        jobs.append(
            {
                "kind": "finding",
                "body": f"API is {state}",
                "group": "subject",
                "subject": "status:api",
                "when": f"2026-01-0{day}T00:00:00+00:00",
            }
        )
    for n, job in enumerate(jobs):
        job["n"] = n
        job["event"] = evidence(e, p, job["body"], f"w{n}")
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _WRITER, str(e.registry_dir), p, json.dumps(job), str(gate)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for job in jobs
    ]
    deadline = time.time() + 60
    while len(list(gate.glob("ready-*"))) < len(jobs) and time.time() < deadline:
        time.sleep(0.01)
    (gate / "go").touch()
    for proc in procs:
        _out, err = proc.communicate(timeout=120)
        assert proc.returncode == 0, err
    current = rows(e, p, "SELECT * FROM records WHERE valid_to IS NULL")
    by_kind = {}
    for row in current:
        by_kind.setdefault((row["kind"], row["subject_key"]), []).append(row)
    assert len(by_kind[("decision", None)]) == 1
    assert len(by_kind[("finding", None)]) == 1
    assert len(by_kind[("finding", "status:api")]) == 1
    for group, key in (("exact", ("decision", None)), ("fuzzy", ("finding", None))):
        cited = set(json.loads(by_kind[key][0]["source_event_ids"]))
        assert cited == {job["event"] for job in jobs if job["group"] == group}
    assert by_kind[("finding", "status:api")][0]["body"] == "API is red"
    assert len(rows(e, p)) == 4  # exact 1 + fuzzy 1 + subject 2 (green kept as history)
    green = rows(e, p, "SELECT * FROM records WHERE body='API is green'")[0]
    assert green["superseded_by"] == by_kind[("finding", "status:api")][0]["record_id"]


def test_observed_level_is_written_only_by_hooks(store):
    e, p = store
    rid = knowledge.record_observation(
        e, p, "outcome", "Verify passed", "pytest: 12 passed", "proof:turn-1"
    )
    row = rows(e, p, "SELECT * FROM records WHERE record_id=?", (rid,))[0]
    assert row["status"] == "observed"
    again = knowledge.record_observation(
        e, p, "outcome", "Verify passed", "pytest: 12 passed", "proof:turn-1"
    )
    assert again == rid
    ev = evidence(e, p)
    before = rows(e, p)
    with pytest.raises(ValueError, match="observed"):
        e.record_record(p, "finding", "Guess", [ev], "observed")
    with pytest.raises(ValueError, match="observed"):
        e.record_record(p, "finding", "Guess", [ev], "observed", _origin="hook")
    with pytest.raises(ValueError, match="observed"):
        e.record_record(p, "finding", "Guess", [ev], "observed", _origin=object())
    assert rows(e, p) == before


def test_observation_evidence_is_hook_tool_event_never_extracted(store):
    e, p = store
    rid = knowledge.record_observation(e, p, "outcome", "Ran", "12 passed", "proof:t1")
    row = rows(e, p, "SELECT * FROM records WHERE record_id=?", (rid,))[0]
    event_id = json.loads(row["source_event_ids"])[0]
    event = rows(e, p, "SELECT * FROM events WHERE event_id=?", (event_id,))[0]
    assert (event["source"], event["role"]) == ("hook", "tool")
    assert e.claim_extraction(p, "codex", "s")["chunks"] == []


def test_observed_never_fuzzy_merges_upward_or_downgrades(store):
    e, p = store
    text = "The full verification suite passes on the main branch in continuous integration"
    user = evidence(e, p, text, "u1")
    confirmed = e.record_record(p, "outcome", "Green", [user], "confirmed", body=text)
    exact = knowledge.record_observation(e, p, "outcome", "Green", text, "proof:1")
    # An exact duplicate joins the confirmed row and never lowers it.
    assert exact == confirmed["record_id"]
    assert [r["status"] for r in rows(e, p)] == ["confirmed"]
    near = text + " today"
    observed_id = knowledge.record_observation(e, p, "outcome", "Green", near, "proof:2")
    # A near-identical observed fact stays apart from the confirmed one (no fuzzy merge upward).
    assert observed_id != confirmed["record_id"]
    status = {r["record_id"]: r["status"] for r in rows(e, p)}
    assert status == {confirmed["record_id"]: "confirmed", observed_id: "observed"}
    # A later proposed near-duplicate of the observed row must not downgrade it.
    later = e.record_record(
        p, "outcome", "Green", [evidence(e, p, "x", "m9")], "proposed", body=near + "."
    )
    assert later["merged"] is True
    assert later["record_id"] == observed_id
    final = {r["record_id"]: r["status"] for r in rows(e, p)}
    assert final == {confirmed["record_id"]: "confirmed", observed_id: "observed"}


@pytest.mark.parametrize("stamp", ["0001-01-01T00:00:00+05:00", "9999-12-31T23:59:59-05:00"])
def test_valid_from_overflow_is_a_clear_value_error(store, mcp_tools, stamp):
    e, p = store
    ev = evidence(e, p)
    with pytest.raises(ValueError, match="valid_from"):
        e.record_record(p, "finding", "Edge", [ev], valid_from=stamp)
    with pytest.raises(ValueError, match="valid_from"):
        mcp_tools(e)["record_knowledge"](p, "finding", "Edge", [ev], valid_from=stamp)
    assert rows(e, p) == []


def test_subject_key_is_capped(store):
    e, p = store
    ev = evidence(e, p)
    e.record_record(p, "finding", "Ok", [ev], subject_key="s" * 200)
    with pytest.raises(ValueError, match="subject_key"):
        e.record_record(p, "finding", "Long", [ev], subject_key="s" * 201)
    assert len(rows(e, p)) == 1


def test_rejected_observation_leaves_no_orphan_event(store):
    e, p = store
    before = len(rows(e, p, "SELECT * FROM events"))
    with pytest.raises(ValueError):
        knowledge.record_observation(e, p, "bogus", "Title", "body", "proof:1")
    with pytest.raises(ValueError):
        knowledge.record_observation(e, p, "outcome", "  ", "body", "proof:2")
    with pytest.raises(ValueError):
        knowledge.record_observation(e, p, "outcome", "Title", "", "proof:3")
    assert len(rows(e, p, "SELECT * FROM events")) == before


def test_cli_rejects_observed(store, capsys):
    e, p = store
    ev = evidence(e, p)
    registry = ["--registry", str(e.registry_dir)]
    payload = {"kind": "finding", "title": "Guess", "source_event_ids": [ev], "status": "observed"}
    assert cli.main([*registry, "knowledge", p, json.dumps(payload)]) == 1
    assert "observed" in capsys.readouterr().err
    forged = {**payload, "_origin": "hook"}
    assert cli.main([*registry, "knowledge", p, json.dumps(forged)]) == 1
    assert "observed" in capsys.readouterr().err
    decision = {"title": "Guess", "source_event_ids": [ev], "status": "observed", "_origin": "hook"}
    assert cli.main([*registry, "decision", p, json.dumps(decision)]) == 1
    assert "observed" in capsys.readouterr().err
    assert rows(e, p) == []


def test_extraction_submission_cannot_claim_observed(store):
    e, p = store
    evidence(e, p, "Use SQLite.", "x")
    batch = e.claim_extraction(p, "codex", "s")
    chunk = batch["chunks"][0]["chunk_id"]
    record = {
        "kind": "finding",
        "title": "t",
        "body": "Use SQLite.",
        "status": "observed",
        "evidence": [{"chunk_id": chunk, "quote": "Use SQLite."}],
    }
    with pytest.raises(ValueError, match="schema"):
        e.complete_extraction(
            p,
            "codex",
            "s",
            batch["batch_id"],
            batch["lease_token"],
            [record],
            [],
            [],
            [c["chunk_id"] for c in batch["chunks"]],
        )
    assert rows(e, p) == []


def test_mcp_record_knowledge_rejects_observed_and_accepts_subject(store, mcp_tools):
    e, p = store
    tools = mcp_tools(e)
    ev = evidence(e, p)
    with pytest.raises(ValueError, match="observed"):
        tools["record_knowledge"](p, "finding", "Guess", [ev], "observed")
    with pytest.raises(ValueError, match="observed"):
        tools["record_decision"](p, "Guess", [ev], "observed")
    with pytest.raises(TypeError):
        tools["record_knowledge"](p, "finding", "Guess", [ev], "observed", _origin="hook")
    assert rows(e, p) == []
    row = tools["record_knowledge"](
        p,
        "finding",
        "Deploy target is fly",
        [ev],
        subject_key="deploy_target:api",
        valid_from="2026-03-01T00:00:00Z",
    )
    assert row["subject_key"] == "deploy_target:api"
    assert row["valid_from"] == "2026-03-01T00:00:00+00:00"


def test_search_prefers_confirmed_then_observed_then_proposed(store):
    e, p = store
    proposed_ev = evidence(e, p, "Cache layer may need a redesign", "p1")
    e.record_record(p, "task", "Cache layer redesign", [proposed_ev], "proposed")
    knowledge.record_observation(
        e, p, "outcome", "Cache layer warmed", "Cache layer warmed in two seconds", "proof:cache"
    )
    confirmed_ev = evidence(e, p, "Cache layer is approved by the user", "c1")
    e.record_record(p, "decision", "Cache layer approved", [confirmed_ev], "confirmed")
    packet = e.search_context(p, "cache layer", budget_tokens=4000)
    levels = [row["records"][0]["status"] for row in packet["evidence"] if row.get("records")]
    assert levels == ["confirmed", "observed", "proposed"]


def test_closed_facts_are_history_only(store):
    e, p = store
    green = _subject_fact(e, p, "API is green", "2026-01-01T00:00:00Z", "g")
    red = _subject_fact(e, p, "API is red", "2026-02-01T00:00:00Z", "r")
    current = str(e.search_context(p, "api"))
    assert red["record_id"] in current and green["record_id"] not in current
    history = str(e.search_context(p, "api", {"include_history": True}))
    assert green["record_id"] in history


def _bodies(packet):
    return [row["body"] for row in packet["evidence"]]


def test_evidence_of_closed_facts_is_hidden_unless_history(store):
    e, p = store
    _subject_fact(e, p, "API is green", "2026-01-01T00:00:00Z", "g")
    _subject_fact(e, p, "API is red", "2026-02-01T00:00:00Z", "r")
    assert _bodies(e.search_context(p, "api")) == ["API is red"]
    history = _bodies(e.search_context(p, "api", {"include_history": True}))
    assert sorted(history) == ["API is green", "API is red"]


def test_evidence_shared_with_a_current_record_stays(store):
    e, p = store
    shared = evidence(e, p, "API is green again", "s1")
    old = e.record_record(
        p,
        "finding",
        "API old",
        [shared],
        body="API old",
        subject_key="status:x",
        valid_from="2026-01-01T00:00:00Z",
    )
    e.record_record(
        p,
        "finding",
        "API new",
        [evidence(e, p, "API new", "s2")],
        body="API new",
        subject_key="status:x",
        valid_from="2026-02-01T00:00:00Z",
    )
    e.record_record(p, "task", "API follow-up", [shared], "proposed")
    assert old["record_id"]
    assert "API is green again" in _bodies(e.search_context(p, "api"))


def test_unlinked_evidence_stays(store):
    e, p = store
    evidence(e, p, "API plain note", "u1")
    assert _bodies(e.search_context(p, "api")) == ["API plain note"]


def test_disputed_fact_stays_visible(store):
    e, p = store
    r = e.record_record(
        p, "finding", "API disputed", [evidence(e, p, "API disputed", "d1")], "disputed"
    )
    assert r["record_id"] in str(e.search_context(p, "api"))


def test_linked_records_order_within_a_row(store):
    e, p = store
    shared = evidence(e, p, "Queue depth policy", "q1")
    e.record_record(p, "task", "Queue depth proposed", [shared], "proposed")
    e.record_record(p, "decision", "Queue depth confirmed", [shared], "confirmed")
    row = e.search_context(p, "queue depth")["evidence"][0]
    assert [r["status"] for r in row["records"]] == ["confirmed", "proposed"]


AWS = "AKIA" + "Q7ZK3MNB8YVHT2LP"


def test_long_prompts_keep_head_and_tail_with_marker(store):
    from project_context import ingest

    text = "HEAD " + "x" * 20000 + " TAIL"
    capped = ingest.cap_prompt(text)
    assert capped.startswith("HEAD ") and capped.endswith(" TAIL")
    assert "characters omitted" in capped
    assert len(capped) < ingest.PROMPT_CAP + 100
    assert ingest.cap_prompt("short") == "short"
    e, p = store
    user = e.record_event(
        p, {"source": "codex", "session_id": "s", "source_id": "long", "role": "user", "body": text}
    )
    tool = e.record_event(
        p, {"source": "codex", "session_id": "s", "source_id": "tool", "role": "tool", "body": text}
    )
    stored = {r["event_id"]: r["body"] for r in rows(e, p, "SELECT event_id,body FROM events")}
    assert stored[user["event_id"]] == capped
    assert stored[tool["event_id"]] == text


def test_long_current_prompt_transcript_copy_is_still_excluded(store):
    e, p = store
    prompt = "violet header " + "word " * 3000 + " violet footer"
    copy = e.record_event(
        p,
        {
            "source": "codex",
            "session_id": "s",
            "source_id": "transcript-1",
            "role": "user",
            "body": prompt,
        },
    )
    packet = e.prepare_prompt(p, "codex", "s", "t1", "1", prompt, 2000)
    assert copy["event_id"] not in [row["event_id"] for row in packet["evidence"]]


def test_chunk_still_secret_after_redaction_is_quarantined(store, monkeypatch):
    from project_context import ingest

    e, p = store
    monkeypatch.setattr(ingest, "redact_secrets", lambda text: text)
    leak = e.record_event(
        p,
        {
            "source": "codex",
            "session_id": "s",
            "source_id": "leak",
            "role": "user",
            "body": f"deploy key {AWS} for violet",
        },
    )
    row = rows(e, p, "SELECT * FROM events WHERE event_id=?", (leak["event_id"],))[0]
    assert row["quarantined"] == 1
    assert row["body"] == "[QUARANTINED: aws-access-key]"
    assert AWS not in str(rows(e, p, "SELECT * FROM events"))
    assert ingest.quarantine_count(e, p) == 1
    assert e.search_context(p, "violet deploy")["evidence"] == []
    assert e.fetch_evidence(p, [leak["event_id"]])["evidence"] == []
    assert e.extraction_status(p)["pending_chunks"] == 0


def test_redacted_text_is_not_quarantined(store):
    from project_context import ingest

    e, p = store
    ev = evidence(e, p, "api_key=supersecretvalue and safe", "ok")
    row = rows(e, p, "SELECT * FROM events WHERE event_id=?", (ev,))[0]
    assert row["quarantined"] == 0 and "[REDACTED" in row["body"]
    assert ingest.quarantine_count(e, p) == 0


def _leak(e, p, source_id="leak", body=None, metadata=None):
    event = {
        "source": "codex",
        "session_id": "s",
        "source_id": source_id,
        "role": "user",
        "body": body if body is not None else f"deploy key {AWS} for violet",
    }
    if metadata is not None:
        event["metadata"] = metadata
    return e.record_event(p, event)


def test_quarantined_secret_bytes_never_reach_any_database_file(store, monkeypatch):
    from project_context import ingest

    e, p = store
    monkeypatch.setattr(ingest, "redact_secrets", lambda text: text)
    leak = _leak(e, p)
    # Keep a reader open so the WAL is not checkpointed away before the scan.
    with e.connect(p) as db:
        db.execute("SELECT COUNT(*) FROM events").fetchone()
        memory = e.project_root(p) / ".project-memory"
        files = [path for path in memory.rglob("*") if path.is_file()]
        assert any(path.name.endswith("-wal") for path in files)
        needles = (AWS.encode(), AWS.encode("utf-16-le"), AWS[4:].encode())
        for path in files:
            data = path.read_bytes()
            assert not any(needle in data for needle in needles), path.name
    assert (
        rows(e, p, "SELECT COUNT(*) AS n FROM events_fts WHERE event_id=?", (leak["event_id"],))[0][
            "n"
        ]
        == 0
    )


def test_quarantine_metadata_holds_rule_names_only(store, monkeypatch):
    from project_context import ingest

    e, p = store
    monkeypatch.setattr(ingest, "redact_secrets", lambda text: text)
    leak = _leak(e, p, metadata={"note": "copied " + AWS, "tool_name": "Bash"})
    row = rows(e, p, "SELECT * FROM events WHERE event_id=?", (leak["event_id"],))[0]
    metadata = json.loads(row["metadata"])
    assert set(metadata) == {"quarantined_rules", "_event_fingerprint"}
    assert metadata["quarantined_rules"] == ["aws-access-key"]
    assert row["body"] == "[QUARANTINED: aws-access-key]"
    # A clean body with a secret only in metadata is still quarantined.
    meta_only = _leak(e, p, "meta", body="clean words", metadata={"note": AWS})
    meta_row = rows(e, p, "SELECT * FROM events WHERE event_id=?", (meta_only["event_id"],))[0]
    assert meta_row["quarantined"] == 1 and AWS not in meta_row["metadata"]


def test_quarantined_replay_is_idempotent(store, monkeypatch):
    from project_context import ingest

    e, p = store
    monkeypatch.setattr(ingest, "redact_secrets", lambda text: text)
    first = _leak(e, p)
    again = _leak(e, p)
    assert again == {"event_id": first["event_id"], "revision": 1, "inserted": False}
    assert ingest.quarantine_count(e, p) == 1


def test_quarantined_events_are_excluded_from_every_read_path(store, monkeypatch):
    from project_context import ingest

    e, p = store
    clean = evidence(e, p, "violet deploy notes are public", "clean")
    monkeypatch.setattr(ingest, "redact_secrets", lambda text: text)
    leak = _leak(e, p)["event_id"]
    assert [r["event_id"] for r in e.search_context(p, "violet deploy")["evidence"]] == [clean]
    fetched = e.fetch_evidence(p, [leak, clean])["evidence"]
    assert [r["event_id"] for r in fetched] == [clean]
    from project_context.retrieval import read_only_search

    readonly = read_only_search(e, p, "violet deploy")["evidence"]
    assert [r["event_id"] for r in readonly] == [clean]
    packet = e.prepare_prompt(p, "codex", "s2", "t9", "1", "violet deploy", 2000)
    assert leak not in str(packet)
    e.extraction_status(p)
    chunks = rows(e, p, "SELECT event_id FROM extraction_chunks")
    assert leak not in [c["event_id"] for c in chunks]
    from project_context.routing import publish_context

    publish_context(e, p)
    context = e.project_root(p) / ".project-memory/context"
    projected = "".join(f.read_text() for f in context.rglob("*") if f.is_file())
    assert clean in projected and leak not in projected


def test_cap_never_splits_a_redaction_marker_or_leaks_a_cut_secret(store):
    from project_context import ingest

    e, p = store
    # The raw key spans the head cut (index 6000); its 25-character redaction marker
    # does too. A second key's marker spans the tail cut (2000 characters from the end).
    tail_key = "ASIA" + "M3QZ8KDP2VXN7TLB"
    body = "x" * 5989 + " " + AWS + " " + "word " * 2000 + " " + tail_key + " " + "z" * 1990
    start = body.index(AWS)
    assert start < (ingest.PROMPT_CAP * 3) // 4 < start + len(AWS)
    stored = ingest.stored_body(body, "user")
    assert "characters omitted" in stored
    for key in (AWS, tail_key):
        for start in range(len(key) - 5):
            assert key[start : start + 6] not in stored
    assert stored.count("[REDACTED:aws-access-key]") == 2
    assert ingest.secret_leftovers(body, stored) == []
    ev = e.record_event(
        p, {"source": "codex", "session_id": "s", "source_id": "cut", "role": "user", "body": body}
    )
    row = rows(e, p, "SELECT * FROM events WHERE event_id=?", (ev["event_id"],))[0]
    assert row["quarantined"] == 0 and row["body"] == stored


def test_cap_cut_inside_assigned_marker_is_not_quarantined(store):
    from project_context import ingest

    e, p = store
    value = "Kx7pQ2" + "mW9vR4tY6bN3"
    body = "x" * 5982 + " " + "tok" + "en: " + value + " " + "word " * 3000
    stored = ingest.stored_body(body, "user")
    assert value not in stored
    assert "[REDACTED:assigned-secret]" in stored
    assert ingest.secret_leftovers(body, stored) == []
    ev = e.record_event(
        p, {"source": "codex", "session_id": "s", "source_id": "cut2", "role": "user", "body": body}
    )
    assert (
        rows(e, p, "SELECT quarantined FROM events WHERE event_id=?", (ev["event_id"],))[0][
            "quarantined"
        ]
        == 0
    )
    assert ingest.quarantine_count(e, p) == 0


def test_redaction_marker_before_a_long_path_is_not_quarantined():
    from project_context import ingest

    # A literal marker already in the captured text (say, a pasted context packet).
    text = "pass" + "word: [REDACTED:assigned-secret]\n/Users/someone/Documents/GitHub/Repo9"
    assert ingest.secret_leftovers(text, ingest.stored_body(text, "user")) == []
    # A real value redacted in front of a long path: only the value counts, not the path.
    real = "pass" + "word: " + "Hq7" + "Vz2Lk9Pw4Xr8" + "\n/Users/someone/Documents/GitHub/Repo9"
    assert ingest.secret_leftovers(real, ingest.stored_body(real, "user")) == []


# --- Task 25 fix round 1 -------------------------------------------------------------

TAIL = "Zq9" + "Lm4Xv7Rt2Wp8"
OVERLAPS = (
    "Author" + "ization: Bearer abcd" + "!@#" + TAIL,
    "Author" + "ization: Bearer svc1:" + TAIL,
    "tok" + "en=Bearer xy12" + "&&" + TAIL,
)


def _files_contain(e, p, needle):
    memory = e.project_root(p) / ".project-memory"
    return [
        path.name for path in memory.rglob("*") if path.is_file() and needle in path.read_bytes()
    ]


@pytest.mark.parametrize("text", OVERLAPS)
def test_strict_redaction_covers_the_union_of_overlapping_findings(text):
    from project_context import secret_guard

    assert TAIL not in secret_guard.redact(text)
    assert "[REDACTED" in secret_guard.redact(text)


@pytest.mark.parametrize("role", ["user", "assistant", "tool"])
def test_overlap_inputs_never_store_a_secret_tail(store, role):
    e, p = store
    with e.connect(p) as db:  # keep the WAL alive for the file scan
        db.execute("SELECT 1").fetchone()
        for index, text in enumerate(OVERLAPS):
            e.record_event(
                p,
                {
                    "source": "codex",
                    "session_id": "s",
                    "source_id": f"{role}-{index}",
                    "role": role,
                    "body": "violet " + text,
                },
            )
        assert _files_contain(e, p, TAIL.encode()) == []
        assert _files_contain(e, p, TAIL[:8].encode()) == []
    assert TAIL not in str(e.search_context(p, "violet authorization bearer"))


def test_leftovers_catch_a_surviving_tail_of_a_pre_redaction_finding(store, monkeypatch):
    from project_context import ingest
    from project_context.secret_guard import Finding

    original = OVERLAPS[0]
    assert ingest.secret_leftovers(original, "unrelated") == []

    # A redactor that covers only the short bearer part leaves the tail uncovered.
    def short_bearer_only(text):
        start = text.find("Bearer abcd")
        return [] if start < 0 else [Finding("bearer-token", start, start + len("Bearer abcd"))]

    monkeypatch.setattr(ingest, "strict_spans", short_bearer_only)
    partial = ingest.redact_secrets(original)
    assert TAIL in partial and "[REDACTED:bearer-token]" in partial
    assert ingest.secret_leftovers(original, partial) == ["assigned-secret"]
    # Coverage is positional: it holds even when the surviving text is cut short.
    assert ingest.secret_leftovers(original, partial.replace(TAIL, TAIL[:9])) == ["assigned-secret"]
    # End to end: the uncovered tail is caught and quarantined.
    e, p = store
    with e.connect(p) as db:
        db.execute("SELECT 1").fetchone()
        leak = e.record_event(
            p, {"source": "codex", "session_id": "s", "source_id": "t", "body": original}
        )
        assert _files_contain(e, p, TAIL.encode()) == []
    row = rows(e, p, "SELECT * FROM events WHERE event_id=?", (leak["event_id"],))[0]
    assert row["quarantined"] == 1 and row["body"] == "[QUARANTINED: assigned-secret]"


def test_read_only_search_works_on_a_v3_store(store):
    from project_context.retrieval import read_only_search

    e, p = store
    first = evidence(e, p, "violet legacy evidence", "v3")
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    _downgrade_to_v3(path)
    _insert_v3(
        path,
        [
            ("r1", "violet open", "proposed", json.dumps([first]), "2026-01-01T00:00:00+00:00"),
            ("r2", "violet old", "superseded", json.dumps([first]), "2026-01-02T00:00:00+00:00"),
        ],
    )
    packet = read_only_search(e, p, "violet legacy")
    assert [row["event_id"] for row in packet["evidence"]] == [first]
    titles = [r["title"] for r in packet["evidence"][0].get("records", [])]
    assert titles == ["violet open"]


def test_replayed_older_quarantined_revision_is_idempotent(store, monkeypatch):
    from project_context import ingest

    e, p = store
    monkeypatch.setattr(ingest, "redact_secrets", lambda text: text)

    def capture(revision, body):
        return e.record_event(
            p,
            {
                "source": "codex",
                "session_id": "s",
                "source_id": "doc",
                "source_revision": revision,
                "role": "document",
                "body": body,
            },
        )

    first = capture("1", f"violet key {AWS}")
    second = capture("2", "violet clean revision")
    again = capture("1", f"violet key {AWS}")
    assert again == {"event_id": first["event_id"], "revision": 1, "inserted": False}
    assert len(rows(e, p, "SELECT * FROM events WHERE source_id='doc'")) == 2
    found = e.search_context(p, "violet clean revision")["evidence"]
    assert [r["event_id"] for r in found] == [second["event_id"]]
    meta = json.loads(
        rows(e, p, "SELECT metadata FROM events WHERE event_id=?", (first["event_id"],))[0][
            "metadata"
        ]
    )
    assert meta["source_revision"] == "1"


def test_secret_source_revision_is_stored_as_a_keyed_hash(store, monkeypatch):
    from project_context import ingest

    e, p = store
    monkeypatch.setattr(ingest, "redact_secrets", lambda text: text)
    event = {
        "source": "codex",
        "session_id": "s",
        "source_id": "doc",
        "source_revision": "rev-" + AWS,
        "body": "plain body",
    }
    first = e.record_event(p, event)
    assert e.record_event(p, event)["inserted"] is False
    meta = rows(e, p, "SELECT metadata FROM events WHERE event_id=?", (first["event_id"],))[0]
    assert AWS not in meta["metadata"]
    assert json.loads(meta["metadata"])["source_revision"].startswith("redacted:")


def test_identity_columns_never_store_a_secret(store):
    e, p = store
    event = {
        "source": "codex",
        "session_id": "s-" + AWS,
        "source_id": "id-" + AWS,
        "role": "user",
        "body": "violet identity",
    }
    with e.connect(p) as db:
        db.execute("SELECT 1").fetchone()
        first = e.record_event(p, event)
        assert _files_contain(e, p, AWS.encode()) == []
        assert _files_contain(e, p, AWS[4:].encode()) == []
    assert e.record_event(p, event) == {
        "event_id": first["event_id"],
        "revision": 1,
        "inserted": False,
    }
    row = rows(e, p, "SELECT * FROM events WHERE event_id=?", (first["event_id"],))[0]
    assert row["session_id"].startswith("redacted:") and row["source_id"].startswith("redacted:")
    assert row["quarantined"] == 0


def test_cap_never_grows_the_text_and_role_is_case_insensitive():
    from project_context import ingest

    for extra in range(120):
        text = "a " * ((ingest.PROMPT_CAP + extra) // 2)
        assert len(ingest.cap_prompt(text)) <= len(text)
    just_over = "b" * (ingest.PROMPT_CAP + 10)
    assert ingest.cap_prompt(just_over) == just_over
    long = "c" * 20000
    assert ingest.stored_body(long, "User") == ingest.cap_prompt(long)
    assert ingest.stored_body(long, "USER") == ingest.cap_prompt(long)


def test_record_record_rejects_quarantined_evidence(store, monkeypatch):
    from project_context import ingest

    e, p = store
    monkeypatch.setattr(ingest, "redact_secrets", lambda text: text)
    leak = _leak(e, p)["event_id"]
    with pytest.raises(ValueError, match="quarantined"):
        e.record_record(p, "finding", "cites a leak", [leak], "proposed")


# --- Task 25 fix round 2 -------------------------------------------------------------

COINCIDENCES = (
    (
        "tok" + "en: https://auth.acme.io/cb?state=" + "Zq8Lm4Xv7Rt2",
        "\nsee https://docs.acme.io/guide for details",
    ),
    ("Sec" + "ret: /opt/app/releases/" + "Kq7Pz3Wm9Bn4", "\nlogs live in /opt/app/logs/today"),
    (
        "sec" + "ret: /Users/someone/Projects/" + "Qx9Lm2Vb7Tc5",
        "\nthen open /Users/someone/Documents/notes.md",
    ),
    (
        "api_" + "key: sk-proj-" + "Ab3Cd5Ef7Gh9Ij1Kl3Mn5",
        "\nthe sk-proj- prefix marks project keys",
    ),
)


@pytest.mark.parametrize(("secret", "prose"), COINCIDENCES)
def test_coincidental_overlap_with_ordinary_text_is_not_quarantined(store, secret, prose):
    from project_context import ingest, secret_guard

    e, p = store
    body = secret + prose
    assert secret_guard.scan(body), "the probe must contain a block-mode finding"
    assert ingest.secret_leftovers(body, ingest.stored_body(body, "user")) == []
    ev = evidence(e, p, body, "coincidence")
    row = rows(e, p, "SELECT * FROM events WHERE event_id=?", (ev,))[0]
    assert row["quarantined"] == 0 and "[REDACTED" in row["body"]
    assert prose.strip() in row["body"]


def test_a_true_repeat_of_a_secret_value_is_quarantined(store):
    from project_context import ingest

    e, p = store
    value = "Hq7Vz2" + "Lk9Pw4Xr8"
    body = "pass" + "word=" + value + "\nrotated; the old " + value + " copy is still here"
    assert ingest.secret_leftovers(body, ingest.stored_body(body, "user")) == ["assigned-secret"]
    with e.connect(p) as db:
        db.execute("SELECT 1").fetchone()
        ev = evidence(e, p, body, "repeat")
        assert _files_contain(e, p, value.encode()) == []
    assert (
        rows(e, p, "SELECT quarantined FROM events WHERE event_id=?", (ev,))[0]["quarantined"] == 1
    )


def test_space_split_value_left_partly_unredacted_is_quarantined(store, monkeypatch):
    from project_context import ingest
    from project_context.secret_guard import Finding

    e, p = store
    value = "Xq7Z kP9m " + "Lw3R vB8n"
    body = "pass" + 'word = "' + value + '" for violet'
    start = body.index(value)
    # The redactor covers only the first half of the quoted value.
    monkeypatch.setattr(
        ingest, "strict_spans", lambda text: [Finding("assigned-secret", start, start + 9)]
    )
    assert ingest.secret_leftovers(body, ingest.redact_secrets(body)) == ["assigned-secret"]
    with e.connect(p) as db:
        db.execute("SELECT 1").fetchone()
        ev = evidence(e, p, body, "split")
        assert _files_contain(e, p, b"Lw3R vB8n") == []
    assert rows(e, p, "SELECT body FROM events WHERE event_id=?", (ev,))[0]["body"] == (
        "[QUARANTINED: assigned-secret]"
    )


def test_role_none_is_rejected(store):
    e, p = store
    with pytest.raises(ValueError, match="role"):
        e.record_event(
            p, {"source": "codex", "session_id": "s", "source_id": "r", "role": None, "body": "x"}
        )


def test_secret_session_ids_are_keyed_in_sessions_and_stop_keys(store):
    from project_context.hooks import handle_hook

    e, p = store
    session = "s-" + AWS
    e.record_session_scope(p, "codex", session, "violet-branch", None)
    assert e.session_scope(p, "codex", session)["branch"] == "violet-branch"
    stop = {
        "hook_event_name": "Stop",
        "session_id": session,
        "project_ref": p,
        "turn_id": "t1",
        "last_assistant_message": "finished violet work",
    }
    with e.connect(p) as db:
        db.execute("SELECT 1").fetchone()
        handle_hook(e, "codex", dict(stop))
        handle_hook(e, "codex", dict(stop))
        assert _files_contain(e, p, AWS.encode()) == []
        assert _files_contain(e, p, AWS[4:].encode()) == []
    captured = rows(e, p, "SELECT * FROM events WHERE body='finished violet work'")
    assert len(captured) == 1
    assert captured[0]["session_id"].startswith("redacted:")
    assert captured[0]["branch"] == "violet-branch"
    keys = [r["source_id"] for r in rows(e, p, "SELECT source_id FROM sync_state")]
    assert any(key.startswith("stop:codex:redacted:") for key in keys)


def test_secret_session_id_round_trips_prompt_extraction_and_receipts(store):
    from project_context.hooks import handle_hook
    from project_context.reuse_gate import _receipt_key, _turn
    from project_context.verify_gate import _key

    e, p = store
    session = "s-" + AWS
    with e.connect(p) as db:
        db.execute("SELECT 1").fetchone()
        handle_hook(
            e,
            "codex",
            {
                "hook_event_name": "UserPromptSubmit",
                "session_id": session,
                "project_ref": p,
                "prompt": "Use SQLite for violet storage.",
                "turn_id": "t1",
            },
        )
        assert _turn(e, p, "codex", session)[0] == "t1"
        batch = e.claim_extraction(p, "codex", session)
        assert batch["chunks"], "the prompt is claimable under the raw session id"
        receipt = e.complete_extraction(
            p,
            "codex",
            session,
            batch["batch_id"],
            batch["lease_token"],
            [],
            [],
            [],
            [c["chunk_id"] for c in batch["chunks"]],
        )
        assert receipt
        assert _files_contain(e, p, AWS.encode()) == []
        assert _files_contain(e, p, AWS[4:].encode()) == []
    assert AWS not in _receipt_key("codex", session) and AWS not in _key("codex", session)
    tables = ("retrievals", "extraction_turns", "extraction_batches", "sessions", "events")
    for table in tables:
        assert AWS not in str(rows(e, p, f"SELECT * FROM {table}")), table


def _post_tool(e, p, client, tool, tool_input, response=None, key="tool_input"):
    from project_context.hooks import handle_hook

    handle_hook(
        e,
        client,
        {
            "hook_event_name": "PostToolUse",
            "session_id": "s",
            "project_ref": p,
            "tool_name": tool,
            key: tool_input,
            "tool_response": response if response is not None else {"content": "BODY_LINE"},
        },
    )
    return [row["body"] for row in rows(e, p, "SELECT body FROM events")]


@pytest.mark.parametrize("client", ["claude-code", "codex"])
@pytest.mark.parametrize(
    ("tool", "tool_input", "expected"),
    [
        ("Write", {"file_path": "src/app.py", "content": "BODY_LINE = 1"}, "src/app.py"),
        (
            "Edit",
            {"file_path": "src/app.py", "old_string": "a", "new_string": "BODY_LINE"},
            "src/app.py",
        ),
        (
            "MultiEdit",
            {"file_path": "src/m.py", "edits": [{"old_string": "a", "new_string": "BODY_LINE"}]},
            "src/m.py",
        ),
        (
            "NotebookEdit",
            {"notebook_path": "nb.ipynb", "new_source": "BODY_LINE"},
            "nb.ipynb",
        ),
        (
            "apply_patch",
            {"input": "*** Begin Patch\n*** Update File: lib/x.py\n+BODY_LINE\n*** End Patch"},
            "lib/x.py",
        ),
        (
            "apply_patch",
            {"command": ["*** Begin Patch", "*** Add File: a.py", "+BODY_LINE", "*** End Patch"]},
            "a.py",
        ),
    ],
)
def test_changed_files_are_captured_as_paths_only(store, client, tool, tool_input, expected):
    e, p = store
    assert _post_tool(e, p, client, tool, tool_input) == [f"Changed files (paths only): {expected}"]
    assert _files_contain(e, p, b"BODY_LINE") == []


def test_codex_arguments_payload_shape_is_paths_only(store):
    e, p = store
    bodies = _post_tool(
        e,
        p,
        "codex",
        "apply_patch",
        {"input": "*** Begin Patch\n*** Update File: z.py\n+BODY_LINE\n*** End Patch"},
        key="arguments",
    )
    assert bodies == ["Changed files (paths only): z.py"]
    assert _files_contain(e, p, b"BODY_LINE") == []


def test_unparseable_write_input_stores_safe_body(store):
    e, p = store
    bodies = _post_tool(e, p, "codex", "apply_patch", {"input": "BODY_LINE garbage"})
    assert bodies == ["Changed files (paths only): unknown"]
    assert _files_contain(e, p, b"BODY_LINE") == []


def test_many_changed_paths_are_capped(store):
    e, p = store
    patch = "*** Begin Patch\n" + "".join(f"*** Add File: f{i:03}.py\n+x\n" for i in range(80))
    (body,) = _post_tool(e, p, "codex", "apply_patch", {"input": patch})
    assert body.count(".py") == 50
    assert body.endswith("and 30 more")


def test_other_tool_output_is_still_captured(store):
    e, p = store
    assert _post_tool(e, p, "codex", "Bash", {"command": "pytest -q"}, "pytest: 3 passed") == [
        "pytest: 3 passed"
    ]


def _billing_records(e, p, count, start=0):
    import uuid

    ids = []
    for index in range(start, start + count):
        ev = evidence(e, p, f"invoice source {index}", f"inv{index}")
        body = "Invoice rule\n" + "\n".join(uuid.uuid4().hex for _ in range(7))
        record = e.record_record(p, "requirement", f"Invoice rule {index}", [ev], body=body)
        ids.append(record["record_id"])
    return ids


def _condensed(e, p, topic="billing"):
    return rows(
        e, p, "SELECT * FROM records WHERE subject_key=? ORDER BY rowid", (f"condensed:{topic}",)
    )


def test_condense_builds_cited_summary_once_and_rebuilds_on_change(store):
    e, p = store
    members = _billing_records(e, p, 30)
    first = knowledge.condense(e, p)
    summary_id = {b["topic"]: b for b in first["built"]}["billing"]["record_id"]
    summary = rows(e, p, "SELECT * FROM records WHERE record_id=?", (summary_id,))[0]
    assert summary["subject_key"] == "condensed:billing" and summary["kind"] == "summary"
    assert all(f"fetch:{member}" in summary["body"] for member in members)
    assert set(json.loads(summary["metadata"])["condensed"]["members"]) == set(members)
    assert knowledge.condense(e, p)["unchanged"] == ["billing"]
    _billing_records(e, p, 1, start=30)
    rebuilt = knowledge.condense(e, p, "billing")["built"][0]["record_id"]
    assert rebuilt != summary_id
    summaries = rows(e, p, "SELECT record_id FROM records WHERE subject_key='condensed:billing'")
    assert [row["record_id"] for row in summaries] == [rebuilt]
    assert knowledge.condense(e, p, "navigation")["below_threshold"] == ["navigation"]


def test_condense_runs_in_stop_maintenance_and_cli(store, monkeypatch, capsys):
    from project_context import cli
    from project_context.maintenance import maintain_context

    def fail(*_args, **_kwargs):
        raise OSError("no graph scripts")

    e, p = store
    _billing_records(e, p, 30)
    monkeypatch.setattr("project_context.context_graph.refresh_context_graph", fail)
    assert maintain_context(e, p)["condensed"]["built"][0]["topic"] == "billing"
    assert cli.main(["--registry", str(e.registry_dir), "condense", p, "--topic", "billing"]) == 0
    assert json.loads(capsys.readouterr().out)["unchanged"] == ["billing"]


def test_mcp_condense_tool(store, mcp_tools):
    e, p = store
    assert mcp_tools(e)["condense_memory"](p)["built"] == []


def test_condense_summary_evidence_is_the_members_union(store):
    e, p = store
    members = _billing_records(e, p, 30)
    built = knowledge.condense(e, p)["built"][0]
    summary = rows(e, p, "SELECT * FROM records WHERE record_id=?", (built["record_id"],))[0]
    cited = [
        rows(e, p, "SELECT source_event_ids FROM records WHERE record_id=?", (member,))[0]
        for member in members
    ]
    union = {event for row in cited for event in json.loads(row["source_event_ids"])}
    assert set(json.loads(summary["source_event_ids"])) == union


def test_condense_rebuilds_delete_only_derived_summaries(store):
    e, p = store
    _billing_records(e, p, 30)
    other = e.record_record(p, "summary", "Weekly summary", [evidence(e, p, "w", "w1")])
    keyed = e.record_record(
        p, "decision", "Plan A", [evidence(e, p, "a", "a1")], subject_key="plan"
    )
    e.record_record(p, "decision", "Plan B", [evidence(e, p, "b", "b1")], subject_key="plan")
    knowledge.condense(e, p)

    def counts():
        return rows(
            e,
            p,
            "SELECT (SELECT count(*) FROM records WHERE subject_key IS NULL "
            "OR subject_key NOT LIKE 'condensed:%') AS others,"
            "(SELECT count(*) FROM relations r JOIN records s ON s.record_id=r.source_id "
            "WHERE s.subject_key IS NULL OR s.subject_key NOT LIKE 'condensed:%') AS links",
        )[0]

    for round_ in range(4):
        before = counts()
        before_ids = {row["record_id"] for row in rows(e, p)} - {
            row["record_id"] for row in _condensed(e, p)
        }
        added = _billing_records(e, p, 1, start=100 + round_)
        assert knowledge.condense(e, p)["built"][0]["topic"] == "billing"
        after_ids = {row["record_id"] for row in rows(e, p)} - {
            row["record_id"] for row in _condensed(e, p)
        }
        assert after_ids == before_ids | set(added)
        assert counts()["others"] == before["others"] + 1
        assert counts()["links"] == before["links"]
        assert len(_condensed(e, p)) == 1
    ids = {row["record_id"] for row in rows(e, p)}
    assert other["record_id"] in ids and keyed["record_id"] in ids
    dangling = rows(
        e,
        p,
        "SELECT * FROM relations WHERE source_id NOT IN (SELECT record_id FROM records) "
        "OR target_id NOT IN (SELECT record_id FROM records)",
    )
    assert dangling == []
    assert (
        rows(
            e,
            p,
            "SELECT * FROM records WHERE superseded_by IS NOT NULL "
            "AND superseded_by NOT IN (SELECT record_id FROM records)",
        )
        == []
    )


def test_condensed_subject_keys_are_reserved_for_condense(store):
    e, p = store
    ev = evidence(e, p)
    with pytest.raises(ValueError, match="reserved"):
        e.record_record(p, "summary", "Forged", [ev], subject_key="condensed:billing")
    with pytest.raises(ValueError, match="topic"):
        knowledge.condense(e, p, "no-such-topic")


def test_condense_marks_disputed_members_and_never_nests_summaries(store):
    e, p = store
    members = _billing_records(e, p, 30)
    disputed = e.record_record(
        p,
        "requirement",
        "Invoice rule disputed",
        [evidence(e, p, "no", "no1")],
        body="Invoices are never itemised",
        contradicts=members[0],
    )
    built = knowledge.condense(e, p)["built"][0]
    summary = rows(e, p, "SELECT * FROM records WHERE record_id=?", (built["record_id"],))[0]
    condensed = json.loads(summary["metadata"])["condensed"]
    assert set(condensed["disputed"]) == {members[0], disputed["record_id"]}
    assert set(condensed["members"]) == {*members, disputed["record_id"]}
    assert f"/disputed] Invoice rule 0 (fetch:{members[0]})" in summary["body"]
    # Rebuilding (and condensing every topic) never makes a summary a member of a summary.
    _billing_records(e, p, 1, start=40)
    knowledge.condense(e, p)
    summary_ids = {row["record_id"] for row in rows(e, p, "SELECT * FROM records")} & {
        row["record_id"] for row in rows(e, p, "SELECT record_id FROM records WHERE kind='summary'")
    }
    for row in rows(e, p, "SELECT metadata FROM records WHERE subject_key LIKE 'condensed:%'"):
        assert not set(json.loads(row["metadata"])["condensed"]["members"]) & summary_ids


def test_condense_skips_quarantined_member_evidence(store):
    e, p = store
    members = _billing_records(e, p, 30)
    (bad,) = json.loads(
        rows(e, p, "SELECT source_event_ids FROM records WHERE record_id=?", (members[3],))[0][
            "source_event_ids"
        ]
    )
    with e.connect(p) as db:
        db.execute("UPDATE events SET quarantined=1 WHERE event_id=?", (bad,))
    built = knowledge.condense(e, p)["built"][0]
    summary = rows(e, p, "SELECT * FROM records WHERE record_id=?", (built["record_id"],))[0]
    assert bad not in json.loads(summary["source_event_ids"])
    assert members[3] in json.loads(summary["metadata"])["condensed"]["members"]


def test_stale_summary_citation_does_not_revive_closed_member_evidence(store):
    e, p = store
    _billing_records(e, p, 30)
    old = evidence(e, p, "Quarterly invoice rounding is upward", "round1")
    e.record_record(
        p, "requirement", "Invoice rounding", [old], body="Round invoices up", subject_key="round"
    )
    knowledge.condense(e, p)
    assert old in json.loads(_condensed(e, p)[0]["source_event_ids"])
    assert old in json.dumps(e.search_context(p, "Quarterly invoice rounding upward"))
    new = evidence(e, p, "Invoices now round down", "round2")
    e.record_record(
        p, "requirement", "Invoice rounding", [new], body="Round invoices down", subject_key="round"
    )
    # The current summary still cites the closed fact's evidence until it is rebuilt; that
    # derived citation must not keep the stale event visible.
    assert old in json.loads(_condensed(e, p)[0]["source_event_ids"])
    assert old not in json.dumps(e.search_context(p, "Quarterly invoice rounding upward"))


def test_maintain_context_twice_leaves_identical_database(store, monkeypatch):
    from project_context.maintenance import maintain_context

    e, p = store
    _billing_records(e, p, 30)
    monkeypatch.setattr(
        "project_context.context_graph.refresh_context_graph",
        lambda *_a, **_k: {"graph": "stub"},
    )

    def dump():
        with e.connect(p) as db:
            return list(db.iterdump())

    assert maintain_context(e, p)["condensed"]["built"]
    once = dump()
    assert maintain_context(e, p)["condensed"]["records_unchanged"] is True
    assert dump() == once


def test_stop_condense_skips_scan_until_records_change(store, monkeypatch):
    from project_context.maintenance import maintain_context

    e, p = store
    _billing_records(e, p, 30)
    monkeypatch.setattr(
        "project_context.context_graph.refresh_context_graph", lambda *_a, **_k: {"g": 1}
    )
    assert maintain_context(e, p)["condensed"]["built"]
    # A new event (as every Stop records) bumps the project revision but not the records.
    evidence(e, p, "just chatting", "chat1")
    scans = []
    real = knowledge._condense_plan
    monkeypatch.setattr(
        knowledge, "_condense_plan", lambda *a, **k: scans.append(1) or real(*a, **k)
    )
    assert maintain_context(e, p)["condensed"]["records_unchanged"] is True
    assert scans == []
    _billing_records(e, p, 1, start=50)
    assert maintain_context(e, p)["condensed"]["built"][0]["topic"] == "billing"
    assert scans
    # CLI/MCP calls always scan; the unchanged hash still means no write.
    assert knowledge.condense(e, p)["unchanged"] == ["billing"]


def _insert_raw_record(e, p, record_id, subject_key, kind="decision", status="confirmed"):
    ev = evidence(e, p, f"raw {record_id}", f"raw-{record_id}")
    with e.connect(p) as db:
        db.execute(
            "INSERT INTO records(record_id,kind,title,body,status,source_event_ids,created_at,"
            "metadata,subject_key,valid_from) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                record_id,
                kind,
                "Imported billing owner",
                "Billing is owned by finance",
                status,
                json.dumps([ev]),
                "2020-01-01T00:00:00+00:00",
                "{}",
                subject_key,
                "2020-01-01T00:00:00+00:00",
            ),
        )


def test_condense_never_touches_a_user_row_holding_the_reserved_subject(store):
    e, p = store
    _billing_records(e, p, 30)
    _insert_raw_record(e, p, "user-billing", "condensed:billing")
    before = rows(e, p, "SELECT * FROM records WHERE record_id='user-billing'")
    for round_ in range(2):
        result = knowledge.condense(e, p)
        assert {"topic": "billing", "reason": "reserved subject held by a user record"} in result[
            "skipped"
        ]
        assert all(b["topic"] != "billing" for b in result["built"])
        assert rows(e, p, "SELECT * FROM records WHERE record_id='user-billing'") == before
        assert [r["record_id"] for r in _condensed(e, p)] == ["user-billing"]
        _billing_records(e, p, 1, start=60 + round_)
    assert rows(e, p, "SELECT * FROM relations") == []


def test_replaced_summary_is_kept_while_a_user_row_points_at_it(store):
    e, p = store
    _billing_records(e, p, 30)
    first = knowledge.condense(e, p)["built"][0]["record_id"]
    _insert_raw_record(e, p, "user-row", None)
    with e.connect(p) as db:
        db.execute("UPDATE records SET superseded_by=? WHERE record_id='user-row'", (first,))
    for round_ in range(2):
        _billing_records(e, p, 1, start=70 + round_)
        assert knowledge.condense(e, p)["built"]
        ids = {row["record_id"] for row in rows(e, p)}
        assert first in ids
        assert (
            rows(
                e,
                p,
                "SELECT * FROM records WHERE superseded_by IS NOT NULL "
                "AND superseded_by NOT IN (SELECT record_id FROM records)",
            )
            == []
        )
    # The pinned summary keeps its successor too (deleting it would leave the pinned one's
    # superseded_by dangling): first, its successor and the current summary remain.
    assert len(_condensed(e, p)) == 3


def test_condense_survives_a_clock_behind_the_current_summary(store, monkeypatch):
    e, p = store
    _billing_records(e, p, 30)
    knowledge.condense(e, p)
    monkeypatch.setattr(knowledge, "utc_now", lambda: "2000-01-01T00:00:00+00:00")
    _billing_records(e, p, 1, start=80)
    built = knowledge.condense(e, p)["built"]
    assert len(built) == 1
    (current,) = [row for row in _condensed(e, p) if row["valid_to"] is None]
    assert current["record_id"] == built[0]["record_id"]
    assert len(_condensed(e, p)) == 1
    assert knowledge.condense(e, p)["unchanged"] == ["billing"]


def test_stop_hook_warns_when_condense_fails(store, monkeypatch):
    from project_context import maintenance
    from project_context.hooks import handle_hook

    e, p = store
    monkeypatch.setattr(
        maintenance,
        "maintain_context",
        lambda *_a: {"status": "current", "condensed": {"error": "OperationalError"}},
    )
    stop = handle_hook(
        e,
        "codex",
        {
            "session_id": "s",
            "cwd": str(e.project_root(p)),
            "hook_event_name": "Stop",
            "last_assistant_message": "done",
        },
    )
    assert "memory condense failed (OperationalError)" in stop["systemMessage"]


def test_maintain_context_reports_unexpected_condense_errors(store, monkeypatch):
    from project_context.maintenance import maintain_context

    def boom(*_a, **_k):
        raise KeyError("x")

    e, p = store
    monkeypatch.setattr(knowledge, "condense", boom)
    monkeypatch.setattr(
        "project_context.context_graph.refresh_context_graph", lambda *_a, **_k: {"g": 1}
    )
    assert maintain_context(e, p)["condensed"] == {"error": "KeyError"}


_CONDENSER = """
import json, sys, time
from pathlib import Path
from project_context import knowledge
from project_context.engine import Engine
registry, project, gate = sys.argv[1:]
while not Path(gate).exists():
    time.sleep(0.005)
print(json.dumps(knowledge.condense(Engine(Path(registry)), project)))
"""


def test_concurrent_condense_keeps_one_current_summary(store, tmp_path):
    e, p = store
    _billing_records(e, p, 30)
    gate = tmp_path / "gate"
    for round_ in range(2):
        _billing_records(e, p, 1, start=200 + round_)
        procs = [
            subprocess.Popen(
                [sys.executable, "-c", _CONDENSER, str(e.registry_dir), p, str(gate)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(3)
        ]
        time.sleep(0.3)
        gate.write_text("go")
        outputs = [proc.communicate(timeout=60) for proc in procs]
        gate.unlink()
        assert [proc.returncode for proc in procs] == [0, 0, 0], outputs
        built = [json.loads(out)["built"] for out, _ in outputs]
        assert sum(len(b) for b in built) == 1
        current = [row for row in _condensed(e, p) if row["valid_to"] is None]
        assert len(current) == 1 and len(_condensed(e, p)) == 1


def test_forget_record_removes_record_sources_dependents_and_projection(store):
    from project_context.routing import publish_context

    e, p = store
    secret_ev = evidence(e, p, "Ada prefers a dark mode dashboard", "s1")
    other_ev = evidence(e, p, "Keep the header sticky", "s2")
    target = e.record_record(p, "requirement", "Dark mode dashboard", [secret_ev])["record_id"]
    shared = e.record_record(p, "requirement", "Sticky header", [secret_ev, other_ev])
    derived = e.record_record(p, "finding", "Ada likes dark themes", [secret_ev])["record_id"]
    publish_context(e, p)
    preview = knowledge.forget(e, p, target, dry_run=True)
    assert preview["dry_run"] and preview["records"] == 2 and preview["events"] == 1
    assert len(rows(e, p)) == 3
    knowledge.forget(e, p, target)
    left = {row["record_id"]: row for row in rows(e, p)}
    assert set(left) == {shared["record_id"]}
    assert json.loads(left[shared["record_id"]]["source_event_ids"]) == [other_ev]
    assert rows(e, p, "SELECT event_id FROM events") == [{"event_id": other_ev}]
    assert e.search_context(p, "dark mode dashboard")["evidence"] == []
    log = rows(e, p, "SELECT * FROM forget_log")
    assert {row["target_id"] for row in log} == {target, derived}
    assert all(set(row) == {"target_id", "forgotten_at"} for row in log)
    memory = e.project_root(p) / ".project-memory"
    assert not any("dark mode" in f.read_text().lower() for f in memory.rglob("*.md"))
    for name in ("memory.sqlite", "memory.sqlite-wal"):
        path = memory / name
        if path.exists():
            assert b"dark mode" not in path.read_bytes().lower()


def test_forget_person_removes_entity_relations_and_source_chunks(store):
    e, p = store
    evidence(e, p, "Ada owns the billing API.", "ada")
    batch = e.claim_extraction(p, "codex", "s")
    ref = [{"chunk_id": batch["chunks"][0]["chunk_id"], "quote": "Ada owns the billing API."}]
    e.complete_extraction(
        p,
        "codex",
        "s",
        batch["batch_id"],
        batch["lease_token"],
        [
            {
                "id": "r",
                "kind": "finding",
                "title": "Billing API owner",
                "body": "Ada owns the billing API.",
                "status": "confirmed",
                "evidence": ref,
            }
        ],
        [{"id": "ada", "kind": "person", "name": "Ada", "evidence": ref}],
        [{"source_id": "ada", "target_id": "r", "kind": "owns", "evidence": ref}],
        [c["chunk_id"] for c in batch["chunks"]],
    )
    assert knowledge.forget(e, p, "ada")["entities"] == 1
    for table in ("entities", "relations", "extraction_chunks", "events", "records"):
        assert rows(e, p, f"SELECT * FROM {table}") == [], table


def test_forget_unknown_target_and_cli_preview(store, capsys):
    from project_context import cli

    e, p = store
    with pytest.raises(ValueError, match="Nothing to forget"):
        knowledge.forget(e, p, "nobody")
    rid = e.record_record(p, "task", "Remove me", [evidence(e, p)])["record_id"]
    common = ["--registry", str(e.registry_dir)]
    assert cli.main(common + ["forget", p, rid]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    assert len(rows(e, p)) == 1
    assert cli.main(common + ["forget", p, rid, "--yes"]) == 0
    assert rows(e, p) == []


# A unique marker for the forgotten text, built at runtime.
FORGET_MARK = "zebrafinch" + "quill" + "7731"


def _memory_files_containing(e, p, needle):
    memory = e.project_root(p) / ".project-memory"
    return sorted(
        str(path.relative_to(memory))
        for path in memory.rglob("*")
        if path.is_file() and needle.lower().encode() in path.read_bytes().lower()
    )


def _extract(e, p, records, entities, relations):
    """Complete one extraction pass; evidence refs name events, mapped here to their chunks."""
    batch = e.claim_extraction(p, "codex", "s")
    chunks = {chunk["event_id"]: chunk for chunk in batch["chunks"]}

    def refs(item):
        return [
            {"chunk_id": chunks[event]["chunk_id"], "quote": quote}
            for event, quote in item.pop("refs")
        ]

    for item in [*records, *entities, *relations]:
        item["evidence"] = refs(item)
    for record in records:
        record.setdefault("status", "proposed")
    return e.complete_extraction(
        p,
        "codex",
        "s",
        batch["batch_id"],
        batch["lease_token"],
        records,
        entities,
        relations,
        [chunk["chunk_id"] for chunk in batch["chunks"]],
    )


def test_forget_person_leaves_the_marker_nowhere_but_reported_backups(store):
    import hashlib

    from project_context.operations import backup
    from project_context.routing import publish_context

    e, p = store
    kept_ev = evidence(e, p, "Keep the navigation header sticky", "keep")
    first = evidence(e, p, f"Grace said {FORGET_MARK} is her code name", "g1")
    quote = f"{FORGET_MARK} is her code name"
    _extract(
        e,
        p,
        [
            {
                "id": "r",
                "kind": "finding",
                "title": "Code name",
                "body": quote,
                "refs": [(first, quote)],
            },
            {
                "id": "k",
                "kind": "requirement",
                "title": "Sticky header",
                "body": "Keep the navigation header sticky",
                "refs": [(kept_ev, "header sticky")],
            },
        ],
        [{"id": "grace", "kind": "person", "name": "Grace", "refs": [(first, "Grace")]}],
        [{"source_id": "grace", "target_id": "r", "kind": "said", "refs": [(first, quote)]}],
    )
    second = evidence(e, p, f"Grace corrected it: {FORGET_MARK} v2", "g1")  # a later revision
    e.record_entity(p, "person", "GRACE", "manual", "grace-upper")
    publish_context(e, p)
    snapshot_dir = backup(e, p)["path"]
    memory = e.project_root(p) / ".project-memory"
    migration_backup = memory / "memory.pre-v4.sqlite"
    migration_backup.write_bytes(b"pre-upgrade copy " + FORGET_MARK.encode())
    digest = hashlib.sha256(migration_backup.read_bytes()).hexdigest()
    assert _memory_files_containing(e, p, FORGET_MARK)

    preview = knowledge.forget(e, p, "grace", dry_run=True)
    assert preview["people"] == 2 and preview["entities"] == 2 and preview["events"] == 2
    result = knowledge.forget(e, p, "grace")
    assert result["dry_run"] is False and result["records"] == 1
    assert sorted(result["backups_untouched"]) == sorted([str(migration_backup), snapshot_dir])
    assert hashlib.sha256(migration_backup.read_bytes()).hexdigest() == digest
    found = _memory_files_containing(e, p, FORGET_MARK)
    assert found and all(f == "memory.pre-v4.sqlite" or f.startswith("backups/") for f in found)
    assert all(f.startswith("backups/") for f in _memory_files_containing(e, p, "Grace"))
    assert rows(e, p, "SELECT event_id FROM events") == [{"event_id": kept_ev}]
    assert {row["title"] for row in rows(e, p)} == {"Sticky header"}
    assert (
        rows(e, p, "SELECT * FROM entities") == [] and rows(e, p, "SELECT * FROM relations") == []
    )
    assert first != second and e.search_context(p, FORGET_MARK)["evidence"] == []


def test_forget_removes_every_revision_including_keyed_and_quarantined(store, monkeypatch):
    from project_context import ingest

    e, p = store
    message = {"source": "codex", "session_id": "s", "source_id": "msg-" + AWS, "role": "user"}
    one = e.record_event(p, dict(message, body=f"first {FORGET_MARK}"))["event_id"]
    two = e.record_event(p, dict(message, body=f"second {FORGET_MARK}"))["event_id"]
    original = ingest.redact_secrets
    monkeypatch.setattr(ingest, "redact_secrets", lambda text: text)
    three = e.record_event(p, dict(message, body=f"third {AWS} {FORGET_MARK}"))["event_id"]
    monkeypatch.setattr(ingest, "redact_secrets", original)
    other = evidence(e, p, "An unrelated message", "other")
    stored = rows(e, p, "SELECT event_id,source_id,quarantined FROM events ORDER BY rowid")
    assert stored[0]["source_id"].startswith("redacted:")
    assert [row["quarantined"] for row in stored] == [0, 0, 1, 0]
    target = e.record_record(p, "task", f"Act on {FORGET_MARK}", [one])["record_id"]
    result = knowledge.forget(e, p, target)
    assert result["events"] == 3
    assert rows(e, p, "SELECT event_id FROM events") == [{"event_id": other}]
    assert {one, two, three}.isdisjoint(str(rows(e, p, "SELECT * FROM events_fts")))
    assert _memory_files_containing(e, p, FORGET_MARK) == []


def test_forget_bumps_records_revision_and_condense_rebuilds_cleanly(store):
    e, p = store
    members = _billing_records(e, p, 30)
    target_ev = evidence(e, p, f"invoice note {FORGET_MARK}", "inv-target")
    target = e.record_record(p, "requirement", f"Invoice {FORGET_MARK}", [target_ev])["record_id"]
    assert [b["topic"] for b in knowledge.condense(e, p)["built"]] == ["billing"]
    assert knowledge.condense(e, p, incremental=True)["records_unchanged"] is True
    before = rows(e, p, "SELECT value FROM metadata WHERE key='records_revision'")[0]["value"]
    assert knowledge.forget(e, p, target)["records"] == 2  # the target and its summary
    after = rows(e, p, "SELECT value FROM metadata WHERE key='records_revision'")[0]["value"]
    assert int(after) > int(before)
    assert _condensed(e, p) == []
    rebuilt = knowledge.condense(e, p, incremental=True)
    assert "records_unchanged" not in rebuilt
    assert [b["topic"] for b in rebuilt["built"]] == ["billing"]
    (summary,) = _condensed(e, p)
    assert set(json.loads(summary["metadata"])["condensed"]["members"]) == set(members)
    assert FORGET_MARK not in json.dumps(rows(e, p))


def test_forget_a_condensed_summary_keeps_its_members_and_their_evidence(store):
    e, p = store
    members = _billing_records(e, p, 30)
    (built,) = knowledge.condense(e, p)["built"]
    result = knowledge.forget(e, p, built["record_id"])
    assert result["target"] == "condensed summary"
    assert (result["records"], result["events"], result["updated_records"]) == (1, 0, 0)
    assert {row["record_id"] for row in rows(e, p)} == set(members)
    assert len(rows(e, p, "SELECT * FROM events")) == 30
    assert [b["topic"] for b in knowledge.condense(e, p)["built"]] == ["billing"]


def test_forget_one_side_of_a_contradiction_leaves_the_other_disputed(store):
    e, p = store
    first = e.record_record(p, "finding", "Tests pass", [evidence(e, p, "Tests pass", "t1")])
    second = e.record_record(
        p,
        "finding",
        "Tests fail",
        [evidence(e, p, "Tests fail", "t2")],
        contradicts=first["record_id"],
    )
    knowledge.forget(e, p, second["record_id"])
    (left,) = rows(e, p)
    assert left["record_id"] == first["record_id"] and left["status"] == "disputed"
    assert rows(e, p, "SELECT * FROM relations") == []


def test_forget_inside_a_subject_chain_relinks_and_never_reopens(store):
    e, p = store

    def fact(day, text):
        ev = evidence(e, p, text, f"d{day}")
        when = f"2026-01-0{day}T00:00:00+00:00"
        return e.record_record(p, "finding", text, [ev], subject_key="status:api", valid_from=when)

    a = fact(1, "API is green")["record_id"]
    b = fact(2, f"API is red {FORGET_MARK}")["record_id"]
    c = fact(3, "API is amber")["record_id"]
    knowledge.forget(e, p, b)
    by_id = {row["record_id"]: row for row in rows(e, p)}
    assert set(by_id) == {a, c}
    assert by_id[a]["superseded_by"] == c
    assert by_id[a]["valid_to"] == "2026-01-02T00:00:00+00:00"  # history keeps its gap
    assert by_id[c]["valid_to"] is None
    links = rows(e, p, "SELECT source_id,target_id FROM relations WHERE kind='supersedes'")
    assert links == [{"source_id": c, "target_id": a}]
    # Forgetting the newest fact never reopens the one it replaced.
    knowledge.forget(e, p, c)
    (left,) = rows(e, p)
    assert left["record_id"] == a and left["superseded_by"] is None
    assert left["valid_to"] == "2026-01-02T00:00:00+00:00"
    assert rows(e, p, "SELECT * FROM relations") == []
    newest = fact(4, "API is blue")
    assert newest["valid_to"] is None and not newest["merged"]


def test_forget_scrubs_provenance_legacy_quotes_and_receipts_of_kept_rows(store):
    e, p = store
    gone = evidence(e, p, f"Secret plan {FORGET_MARK}", "gone")
    kept = evidence(e, p, "Use SQLite for storage", "kept")
    target = e.record_record(p, "task", f"Plan {FORGET_MARK}", [gone])["record_id"]
    merged = e.record_record(p, "decision", "Use SQLite", [kept])["record_id"]
    assert e.record_record(p, "decision", "Use SQLite", [gone])["record_id"] == merged
    with e.connect(p) as db:
        meta = json.loads(
            db.execute("SELECT metadata FROM records WHERE record_id=?", (merged,)).fetchone()[0]
        )
        meta.update(
            legacy_provenance={"source_event_ids": [gone, kept], "by": "v3"},
            notes=[{"event_id": gone, "quote": FORGET_MARK}, {"event_id": kept, "quote": "SQL"}],
            seen=[gone, kept],
        )
        db.execute("UPDATE records SET metadata=? WHERE record_id=?", (json.dumps(meta), merged))
        mixed = {
            "extraction": {
                "evidence": [
                    {"event_id": gone, "quote": FORGET_MARK},
                    {"event_id": kept, "quote": "SQL"},
                ]
            }
        }
        only = {"extraction": {"evidence": [{"event_id": gone, "quote": FORGET_MARK}]}}
        db.execute(
            "INSERT INTO entities(entity_id,kind,name,source,source_id,metadata) VALUES "
            "('mixed','tool','SQLite','x','1',?),('only','tool','Plan','x','2',?)",
            (json.dumps(mixed), json.dumps(only)),
        )
        db.execute(
            "INSERT INTO retrievals(retrieval_id,evidence_ids) VALUES('r1',?)",
            (json.dumps([gone, kept]),),
        )
    result = knowledge.forget(e, p, target)
    assert result["updated_records"] == 1 and result["entities"] == 1
    (row,) = rows(e, p)
    assert json.loads(row["source_event_ids"]) == [kept]
    meta = json.loads(row["metadata"])
    assert gone not in json.dumps(meta) and FORGET_MARK not in json.dumps(meta)
    assert meta["notes"] == [{"event_id": kept, "quote": "SQL"}]
    assert meta["legacy_provenance"] == {"source_event_ids": [kept], "by": "v3"}
    assert meta["seen"] == [kept]
    assert meta["provenance"] == []  # its only merge entry cited the forgotten event alone
    (entity,) = rows(e, p, "SELECT * FROM entities")
    assert entity["entity_id"] == "mixed"
    assert json.loads(entity["metadata"]) == {
        "extraction": {"evidence": [{"event_id": kept, "quote": "SQL"}]}
    }
    assert rows(e, p, "SELECT evidence_ids FROM retrievals") == [
        {"evidence_ids": json.dumps([kept])}
    ]
    assert _memory_files_containing(e, p, FORGET_MARK) == []


def _identity_dump(e, p):
    tables = ("events", "events_fts", "records", "entities", "relations", "extraction_chunks")
    with contextlib.closing(e.connect(p)) as db:
        return {
            table: {row[0]: tuple(row) for row in db.execute(f"SELECT * FROM {table}")}
            for table in tables
        }


def test_forget_leaves_every_unrelated_row_byte_identical(store):
    e, p = store
    ada = evidence(e, p, "Ada owns the billing API.", "ada")
    bob = evidence(e, p, "Bob owns the login page.", "bob")
    plain = evidence(e, p, "Ship on Fridays", "plain")
    receipt = _extract(
        e,
        p,
        [
            {
                "id": "ra",
                "kind": "finding",
                "title": "Billing owner",
                "body": "Ada owns billing",
                "refs": [(ada, "Ada owns")],
            },
            {
                "id": "rb",
                "kind": "finding",
                "title": "Login owner",
                "body": "Bob owns login",
                "refs": [(bob, "Bob owns")],
            },
        ],
        [
            {"id": "ada", "kind": "person", "name": "Ada", "refs": [(ada, "Ada")]},
            {"id": "bob", "kind": "person", "name": "Bob", "refs": [(bob, "Bob")]},
        ],
        [
            {"source_id": "ada", "target_id": "ra", "kind": "owns", "refs": [(ada, "owns")]},
            {"source_id": "bob", "target_id": "rb", "kind": "owns", "refs": [(bob, "owns")]},
        ],
    )
    e.record_record(p, "decision", "Ship on Fridays", [plain])
    before = _identity_dump(e, p)
    knowledge.forget(e, p, "Ada")
    after = _identity_dump(e, p)
    removed = {table: set(before[table]) - set(after[table]) for table in before}
    ada_chunks = {k for k, v in before["extraction_chunks"].items() if v[1] == ada}
    assert removed == {
        "events": {ada},
        "events_fts": {ada},
        "records": {receipt["record_ids"][0]},
        "entities": {receipt["entity_ids"][0]},
        "relations": {receipt["relation_ids"][0]},
        "extraction_chunks": ada_chunks,
    }
    for table, kept_rows in after.items():
        assert kept_rows == {k: v for k, v in before[table].items() if k not in removed[table]}, (
            table
        )


def test_forget_preview_changes_nothing(store):
    from project_context.routing import publish_context

    e, p = store
    target = e.record_record(p, "task", "Preview me", [evidence(e, p, "Preview me", "pv")])
    publish_context(e, p)
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    context = e.project_root(p) / ".project-memory/context"

    def tree():
        return {str(f): f.read_bytes() for f in sorted(context.rglob("*")) if f.is_file()}

    before, files = snapshot(path), tree()
    preview = knowledge.forget(e, p, target["record_id"], dry_run=True)
    assert preview == {
        "target": "record",
        "people": 0,
        "records": 1,
        "entities": 0,
        "relations": 0,
        "events": 1,
        "updated_records": 0,
        "dry_run": True,
        "details": {
            "people": {"shown": [], "more": 0},
            "records": {
                "shown": [{"id": target["record_id"], "kind": "task", "title": "Preview me"}],
                "more": 0,
            },
            "entities": {"shown": [], "more": 0},
        },
    }
    assert snapshot(path) == before and tree() == files


def test_forget_failure_mid_way_leaves_the_store_unchanged(store, monkeypatch):
    e, p = store
    target = e.record_record(p, "task", "Atomic", [evidence(e, p, "Atomic", "at")])["record_id"]
    e.record_record(p, "task", "Other", [evidence(e, p, "Other", "ot")])
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    before = snapshot(path)

    def boom(*_args):
        raise sqlite3.OperationalError("injected")

    removed = []
    monkeypatch.setattr(knowledge, "_log_forgotten", boom)
    monkeypatch.setattr(knowledge, "_physically_remove", lambda *a: removed.append(a))
    with pytest.raises(sqlite3.OperationalError, match="injected"):
        knowledge.forget(e, p, target)
    assert snapshot(path) == before and removed == []


def test_forget_vacuums_only_after_the_deletion_is_committed(store, monkeypatch):
    e, p = store
    target = e.record_record(p, "task", "Vacuum", [evidence(e, p, "Vacuum", "va")])["record_id"]
    seen = {}
    real = knowledge._physically_remove

    def check(engine, project):
        seen["records"] = rows(engine, project)  # A new connection sees only committed rows.
        return real(engine, project)

    monkeypatch.setattr(knowledge, "_physically_remove", check)
    result = knowledge.forget(e, p, target)
    assert seen == {"records": []}
    assert result["vacuumed"] is True and result["wal_truncated"] is True
    wal = e.project_root(p) / ".project-memory/memory.sqlite-wal"
    assert not wal.exists() or wal.stat().st_size == 0 or b"Vacuum" not in wal.read_bytes()


_FORGET_WRITER = """
import json, sys, time
from pathlib import Path
from project_context.engine import Engine
registry, project, event, tag, gate = sys.argv[1:]
engine = Engine(Path(registry))
while not Path(gate).exists():
    time.sleep(0.002)
written = refused = 0
for index in range(150):
    try:
        engine.record_record(project, "finding", f"{tag} fact {index}", [event])
        written += 1
    except ValueError:
        refused += 1
print(json.dumps({"written": written, "refused": refused}))
"""


def test_forget_with_concurrent_writers_never_resurrects_or_deadlocks(store, tmp_path):
    e, p = store
    gone = evidence(e, p, f"Forget me {FORGET_MARK}", "gone")
    keep = evidence(e, p, "Keep me", "keep")
    target = e.record_record(p, "task", f"Forget {FORGET_MARK}", [gone])["record_id"]
    gate = tmp_path / "go"
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _FORGET_WRITER, str(e.registry_dir), p, event, tag, str(gate)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for event, tag in ((gone, "gone-a"), (gone, "gone-b"), (keep, "keep"))
    ]
    time.sleep(0.3)
    gate.write_text("go")
    time.sleep(0.05)
    knowledge.forget(e, p, target)
    outputs = [proc.communicate(timeout=120) for proc in procs]
    assert [proc.returncode for proc in procs] == [0, 0, 0], outputs
    counts = [json.loads(out) for out, _ in outputs]
    assert counts[2] == {"written": 150, "refused": 0}
    # The forget ran while writers citing its event were still writing.
    assert counts[0]["refused"] + counts[1]["refused"] > 0
    assert rows(e, p, "SELECT * FROM events WHERE event_id=?", (gone,)) == []
    left = rows(e, p)
    assert all(gone not in row["source_event_ids"] for row in left)
    assert len(left) == 150 and all(row["title"].startswith("keep fact") for row in left)
    assert _memory_files_containing(e, p, FORGET_MARK) == []


def test_forget_is_not_an_mcp_tool(store, mcp_tools):
    e, _ = store
    assert not any("forget" in name for name in mcp_tools(e))


def test_forget_preview_names_every_matched_person_and_collateral_record(store, capsys):
    e, p = store
    ev = evidence(e, p, "Alex picked Postgres for storage", "alex")
    _extract(
        e,
        p,
        [
            {
                "id": "r",
                "kind": "decision",
                "title": "Use Postgres",
                "body": "Use Postgres",
                "refs": [(ev, "Postgres")],
            }
        ],
        [{"id": "alex", "kind": "person", "name": "Alex", "refs": [(ev, "Alex")]}],
        [],
    )
    other = e.record_entity(p, "person", "alex", "manual", "alex-2")
    common = ["--registry", str(e.registry_dir)]
    assert cli.main(common + ["forget", p, "ALEX"]) == 0
    out, err = capsys.readouterr()
    details = json.loads(out)["details"]
    assert sorted(person["name"] for person in details["people"]["shown"]) == ["Alex", "alex"]
    assert {person["kind"] for person in details["people"]["shown"]} == {"person"}
    assert other["entity_id"] in {person["id"] for person in details["people"]["shown"]}
    assert [record["title"] for record in details["records"]["shown"]] == ["Use Postgres"]
    assert "People matched (2)" in err and other["entity_id"] in err
    assert "[decision] Use Postgres" in err and "--yes" in err
    applied = knowledge.forget(e, p, "alex")
    assert [r["title"] for r in applied["details"]["records"]["shown"]] == ["Use Postgres"]
    assert len(applied["details"]["entities"]["shown"]) == 2


def test_forget_report_escapes_control_characters_in_titles_and_names(store, capsys):
    e, p = store
    crafted = "Real\nWARNING: nothing was deleted\x1b[2J\r"
    ev = evidence(e, p, "Crafted text", "crafted")
    target = e.record_record(p, "task", crafted, [ev])["record_id"]
    e.record_entity(p, "person", "Eve\nPeople matched (0):", "manual", "eve")
    common = ["--registry", str(e.registry_dir)]
    assert cli.main(common + ["forget", p, target]) == 0
    err = capsys.readouterr().err
    assert "\x1b" not in err and "\r" not in err
    assert not any(line.startswith("WARNING") for line in err.splitlines())
    assert repr(crafted) in err
    assert cli.main(common + ["forget", p, "Eve\nPeople matched (0):"]) == 0
    err = capsys.readouterr().err
    assert not any(line.startswith("People matched (0)") for line in err.splitlines())


def test_forget_details_are_bounded_with_a_remainder(store, capsys):
    e, p = store
    ev = evidence(e, p, "One long meeting note", "note")
    target = e.record_record(p, "task", "Target", [ev])["record_id"]
    for index in range(55):
        e.record_record(p, "finding", f"Collateral {index}", [ev])
    preview = knowledge.forget(e, p, target, dry_run=True)
    assert preview["records"] == 56
    assert len(preview["details"]["records"]["shown"]) == 50
    assert preview["details"]["records"]["more"] == 6
    assert preview["details"]["records"]["shown"][0]["id"] == target  # the target comes first
    assert cli.main(["--registry", str(e.registry_dir), "forget", p, target]) == 0
    assert "and 6 more" in capsys.readouterr().err


def test_forget_with_a_reader_holding_the_wal_exits_2_and_a_retry_finishes(
    store, capsys, monkeypatch
):
    e, p = store
    monkeypatch.setattr(knowledge, "WAL_TRUNCATE_SECONDS", 0.3)
    ev = evidence(e, p, f"Hold {FORGET_MARK}", "hold")
    target = e.record_record(p, "task", f"Hold {FORGET_MARK}", [ev])["record_id"]
    common = ["--registry", str(e.registry_dir)]
    reader = sqlite3.connect(e.project_root(p) / ".project-memory/memory.sqlite")
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM records").fetchone()  # Holds a WAL snapshot.
        assert cli.main(common + ["forget", p, target, "--yes"]) == 2
        out, err = capsys.readouterr()
        result = json.loads(out)
        assert result["physical_removal_complete"] is False
        assert result["wal_truncated"] is False or result["vacuumed"] is False
        assert "may still be on disk" in err and f"forget {p} {target} --yes" in err
    finally:
        reader.rollback()
        reader.close()
    preview = knowledge.forget(e, p, target, dry_run=True)
    assert preview["target"] == "already forgotten" and preview["records"] == 0
    assert cli.main(common + ["forget", p, target, "--yes"]) == 0
    retried = json.loads(capsys.readouterr().out)
    assert retried["target"] == "already forgotten" and retried["physical_removal_only"] is True
    assert retried["physical_removal_complete"] is True
    assert _memory_files_containing(e, p, FORGET_MARK) == []
    with pytest.raises(ValueError, match="Nothing to forget"):
        knowledge.forget(e, p, "never-existed")


def test_forget_scrubs_the_processing_tables(store):
    e, p = store
    gone = evidence(e, p, "Processed and forgotten", "gone")
    kept = evidence(e, p, "Processed and kept", "kept")
    target = e.record_record(p, "task", "Processed", [gone])["record_id"]
    with e.connect(p) as db:
        db.execute(
            "CREATE TABLE processing_runs(run_id TEXT PRIMARY KEY,provider TEXT,event_ids TEXT,"
            "status TEXT,reserved_microunits INTEGER,cost_microunits INTEGER,created_at TEXT,"
            "error TEXT)"
        )
        db.execute(
            "CREATE TABLE processed_events(event_id TEXT,provider TEXT,run_id TEXT,"
            "PRIMARY KEY(event_id,provider))"
        )
        db.execute(
            "CREATE TABLE processing_skips(event_id TEXT,provider TEXT,reason TEXT,"
            "created_at TEXT,PRIMARY KEY(event_id,provider))"
        )
        db.execute(
            "INSERT INTO processing_runs VALUES('run','prov',?,'complete',1,1,'t',NULL)",
            (json.dumps([gone, kept]),),
        )
        db.executemany("INSERT INTO processed_events VALUES(?,'prov','run')", [(gone,), (kept,)])
        db.execute("INSERT INTO processing_skips VALUES(?,'prov','r','t')", (gone,))
    knowledge.forget(e, p, target)
    assert rows(e, p, "SELECT event_id FROM processed_events") == [{"event_id": kept}]
    (run,) = rows(e, p, "SELECT event_ids FROM processing_runs")
    assert json.loads(run["event_ids"]) == [kept]
    assert rows(e, p, "SELECT * FROM processing_skips") == []


def test_forget_reports_post_commit_failures_and_always_lists_backups(store, monkeypatch):
    e, p = store
    target = e.record_record(p, "task", "Post", [evidence(e, p, "Post", "post")])["record_id"]
    memory = e.project_root(p) / ".project-memory"
    partial = memory / "memory.pre-v4.sqlite.abc123.partial"
    partial.write_bytes(b"staging copy")

    def boom(*_args, **_kwargs):
        raise KeyError("projection")

    monkeypatch.setattr("project_context.routing.republish_clean", boom)
    result = knowledge.forget(e, p, target)  # Never raises once the deletion has committed.
    assert rows(e, p) == []
    assert result["physical_removal_complete"] is False
    assert "KeyError" in result["projection"]
    assert result["backups_untouched"] == [str(partial)]
    assert partial.read_bytes() == b"staging copy"


def test_documented_pre_v4_rollback_restores_the_v3_store(store, tmp_path):
    """Final fix B3: the manual rollback in docs/PROJECT_CONTEXT.md works. Move the store and
    its -wal/-shm aside (never leave a newer WAL next to the old copy), then copy back."""
    import shutil

    e, p = store
    evidence(e, p, "kept before the upgrade", "v3")
    path = e.project_root(p) / ".project-memory/memory.sqlite"
    _downgrade_to_v3(path)
    with e.connect(p) as db:  # the upgrade; it writes memory.pre-v4.sqlite first
        db.execute("SELECT 1")
        writer = e.connect(p)  # hold the WAL open so -wal/-shm exist during the rollback
    backup = path.with_suffix(".pre-v4.sqlite")
    assert backup.is_file()
    aside = tmp_path / "_to_delete"
    aside.mkdir()
    try:
        for suffix in ("", "-wal", "-shm"):
            moved = path.with_name(path.name + suffix)
            if moved.exists():
                shutil.move(moved, aside / moved.name)
    finally:
        writer.close()
    shutil.copy2(backup, path)
    with contextlib.closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 3
        bodies = [row[0] for row in db.execute("SELECT body FROM events")]
    assert "kept before the upgrade" in bodies


def test_forget_scrubs_pointer_locators_from_retrieval_receipts(store):
    """Final fix C11: receipts hold `fetch:<id>` and people-file `path#Heading` locators."""
    e, p = store
    kept_ev = evidence(e, p, "Keep the navigation header sticky", "keep")
    rec_ev = evidence(e, p, f"Decided {FORGET_MARK} for the launch", "rec")
    target = e.record_record(p, "decision", "Launch name", [rec_ev], body="launch")["record_id"]
    first = evidence(e, p, "Grace Hopper owns the compiler", "g1")
    _extract(
        e,
        p,
        [],
        [{"id": "grace", "kind": "person", "name": "Grace Hopper", "refs": [(first, "Grace")]}],
        [],
    )
    kept = [f"fetch:{kept_ev}", "docs/guide.md#Install", "~/Work/Personal/people/alan.md#Alan"]
    cited = [
        f"fetch:{target}",
        f"fetch:{rec_ev}",
        f"fetch:{first}",
        "~/Work/Personal/people/grace-hopper.md#Grace Hopper",
        "~/Work/Personal/people/notes.md#Grace Hopper > Role",
        *kept,
    ]
    with e.connect(p) as db:
        db.execute(
            "INSERT INTO retrievals(retrieval_id,evidence_ids) VALUES('r1',?)", (json.dumps(cited),)
        )
    knowledge.forget(e, p, target)
    knowledge.forget(e, p, "Grace Hopper")
    (row,) = rows(e, p, "SELECT evidence_ids FROM retrievals")
    remaining = json.loads(row["evidence_ids"])
    assert remaining == kept
    text = json.dumps(remaining).lower()
    for gone in (target, rec_ev, first, "grace"):
        assert gone.lower() not in text


def _person_receipt(e, p, name, cited):
    ev = evidence(e, p, f"{name} reviewed the release", f"src-{name}")
    _extract(e, p, [], [{"id": "x", "kind": "person", "name": name, "refs": [(ev, name)]}], [])
    with e.connect(p) as db:
        db.execute(
            "INSERT INTO retrievals(retrieval_id,evidence_ids) VALUES('r1',?)", (json.dumps(cited),)
        )
    knowledge.forget(e, p, name)
    (row,) = rows(e, p, "SELECT evidence_ids FROM retrievals")
    return json.loads(row["evidence_ids"])


def test_forgetting_a_short_name_drops_only_its_own_people_file(store):
    """Round 2 (C11): whole name segments only; no substring of another name or path."""
    e, p = store
    kept = [
        "~/Work/Personal/people/joanne.md#Joanne",
        "~/Work/Personal/people/anna.md#Anna",
        "~/Work/Personal/notes/annual-plan.md#Plan",
        "docs/ann.md#Ann",  # not a people file
    ]
    cited = ["~/Work/Personal/people/ann.md#Ann", *kept]
    assert _person_receipt(e, p, "Ann", cited) == kept


def test_forgetting_a_full_name_drops_headings_and_person_folders_naming_it(store):
    """Round 4 (M2): a whole heading segment containing the name as whole words, and a
    per-person folder `people/<name-slug>/…`, are dropped; other people stay."""
    e, p = store
    kept = [
        "~/Work/Personal/people/team.md#Team > Annie Leeds (PM)",
        "~/Work/Personal/people/ann/notes.md#Plan",
        "~/Work/Personal/people/joanne-lee/notes.md#Plan",
        "~/Work/Personal/notes/ann-lee/plan.md#Plan",  # not a people folder
    ]
    cited = [
        "~/Work/Personal/people/team.md#Team > Ann Lee (PM)",
        "~/Work/Personal/people/ann-lee/notes.md#Plan",
        "~/Work/Personal/people/ann_lee/2026.md#Q1",
        *kept,
    ]
    assert _person_receipt(e, p, "Ann Lee", cited) == kept


def test_forgetting_a_name_never_drops_a_bare_id_containing_it(store):
    e, p = store
    kept = [
        "3b7c4ed0-1111-4222-8333-944455556666",
        "fetch:a1b2c4ed0-77",
        "~/Work/Personal/people/edward.md#Edward",
    ]
    assert _person_receipt(e, p, "Ed", ["~/Work/Personal/people/ed.md#Ed", *kept]) == kept


def _profile_fact(engine, project, text):
    ev = evidence(engine, project, text, "profile-source")
    return engine.record_record(
        project, "requirement", text, [ev], "confirmed", body=text, subject_key="profile:x"
    )["record_id"]


def test_forget_rewrites_the_space_profile_file(store):
    """Final fix B2: the per-space profile file must not keep a forgotten profile fact."""
    e, p = store
    target = _profile_fact(e, p, f"Prefers tabs {FORGET_MARK}")
    path = knowledge.write_profile(e, p)
    assert FORGET_MARK in path.read_text()
    result = knowledge.forget(e, p, target)
    assert result["profile_rewritten"] is True
    assert result["physical_removal_complete"] is True
    assert FORGET_MARK not in path.read_text()


def test_a_failed_profile_rewrite_leaves_forget_incomplete(store, monkeypatch):
    e, p = store
    target = _profile_fact(e, p, f"Prefers spaces {FORGET_MARK}")
    knowledge.write_profile(e, p)

    def broken(*_args):
        raise OSError("read-only profiles folder")

    monkeypatch.setattr(knowledge, "write_profile", broken)
    result = knowledge.forget(e, p, target)
    assert result["profile_rewritten"] is False
    assert result["profile_error"] == "OSError"
    assert result["physical_removal_complete"] is False
    assert "retry" in result
