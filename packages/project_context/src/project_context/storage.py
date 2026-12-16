"""Project-owned SQLite storage. Schema is shared with operations and projections."""

import contextlib
import json
import os
import sqlite3
import stat
import tempfile
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .dedupe import content_key, normalise
from .models import better_level, json_text, utc_now
from .routing import atomic_write

SCHEMA_VERSION = 4
# A failed upgrade is not retried until this long has passed or the store has changed.
MIGRATION_COOLDOWN_SECONDS = 3600
# Failure marker beside the store; snapshots and restores never copy it (operations.py).
MIGRATION_MARKER = f"migration-v{SCHEMA_VERSION}.failed.json"
# A marker dated further ahead than this clock skew is invalid and removed.
MARKER_CLOCK_SKEW_SECONDS = 300
# Staging copies older than this were abandoned by a killed process.
PARTIAL_MAX_AGE_SECONDS = 600
# The migration report keeps full counts but only this many ids per list.
REPORT_ID_LIMIT = 200
SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY,applied_at TEXT);
CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
INSERT OR IGNORE INTO metadata VALUES('revision','0');
CREATE TABLE IF NOT EXISTS events(
 event_id TEXT PRIMARY KEY,source TEXT NOT NULL,source_id TEXT NOT NULL,
 session_id TEXT NOT NULL,role TEXT NOT NULL,body TEXT NOT NULL,
 content_hash TEXT NOT NULL,revision INTEGER NOT NULL,event_time TEXT,captured_at TEXT NOT NULL,
 metadata TEXT NOT NULL,redacted INTEGER NOT NULL DEFAULT 0,source_status TEXT DEFAULT 'current',
 branch TEXT,UNIQUE(source,session_id,source_id,content_hash));
CREATE TABLE IF NOT EXISTS extraction_events(event_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS extraction_chunks(chunk_id TEXT PRIMARY KEY,event_id TEXT,revision INTEGER,body TEXT,source TEXT,role TEXT,offset_bytes INTEGER,total_bytes INTEGER,state TEXT DEFAULT 'pending',batch_id TEXT);
CREATE INDEX IF NOT EXISTS extraction_pending ON extraction_chunks(state,batch_id);
CREATE TABLE IF NOT EXISTS extraction_batches(batch_id TEXT PRIMARY KEY,client TEXT,session_id TEXT,lease_token TEXT,expires_at REAL,status TEXT,payload_hash TEXT,receipt TEXT);
CREATE INDEX IF NOT EXISTS extraction_receipts ON extraction_batches(client,session_id,status);
CREATE INDEX IF NOT EXISTS events_session ON events(source,session_id);
CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(event_id UNINDEXED,body);
CREATE TABLE IF NOT EXISTS sessions(client TEXT,session_id TEXT,project_id TEXT,
 source_location TEXT,history_coverage TEXT,branch TEXT,worktree TEXT,
 PRIMARY KEY(client,session_id));
CREATE TABLE IF NOT EXISTS records(record_id TEXT PRIMARY KEY,kind TEXT NOT NULL,title TEXT,
 body TEXT NOT NULL,status TEXT NOT NULL,source_event_ids TEXT NOT NULL,created_at TEXT,
 superseded_by TEXT,metadata TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS entities(entity_id TEXT PRIMARY KEY,kind TEXT,name TEXT,
 source TEXT,source_id TEXT,aliases TEXT DEFAULT '[]',metadata TEXT DEFAULT '{}',
 UNIQUE(source,source_id));
CREATE TABLE IF NOT EXISTS relations(relation_id TEXT PRIMARY KEY,source_id TEXT,target_id TEXT,
 kind TEXT,metadata TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS source_bindings(binding_id TEXT PRIMARY KEY,source TEXT,
 scope TEXT,policy TEXT,status TEXT DEFAULT 'selected');
CREATE TABLE IF NOT EXISTS sync_state(source_id TEXT PRIMARY KEY,cursor TEXT,
 earliest TEXT,latest TEXT,last_success TEXT,error TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS jobs(job_id TEXT PRIMARY KEY,kind TEXT,payload TEXT,status TEXT,
 attempts INTEGER DEFAULT 0,next_retry TEXT,idempotency_key TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS retrievals(retrieval_id TEXT PRIMARY KEY,client TEXT,session_id TEXT,
 turn_id TEXT,prompt_revision TEXT,project_revision INTEGER,evidence_ids TEXT,status TEXT,
 token_count INTEGER,latency_ms REAL,router_revision TEXT,topic_ids TEXT,
 created_at TEXT,delivery_receipt TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(record_id UNINDEXED,title,body);
CREATE TRIGGER IF NOT EXISTS records_fts_insert AFTER INSERT ON records BEGIN
 INSERT INTO records_fts(record_id,title,body) VALUES(new.record_id,COALESCE(new.title,''),new.body);
END;
CREATE TRIGGER IF NOT EXISTS records_fts_update AFTER UPDATE OF title,body ON records
 WHEN old.title IS NOT new.title OR old.body IS NOT new.body BEGIN
 DELETE FROM records_fts WHERE record_id=old.record_id;
 INSERT INTO records_fts(record_id,title,body) VALUES(new.record_id,COALESCE(new.title,''),new.body);
END;
CREATE TRIGGER IF NOT EXISTS records_fts_delete AFTER DELETE ON records BEGIN
 DELETE FROM records_fts WHERE record_id=old.record_id;
END;
CREATE TABLE IF NOT EXISTS pointer_files(source TEXT NOT NULL,path TEXT NOT NULL,
 mtime_ns INTEGER NOT NULL,size INTEGER NOT NULL,PRIMARY KEY(source,path));
CREATE TABLE IF NOT EXISTS pointer_chunks(chunk_id TEXT PRIMARY KEY,source TEXT NOT NULL,
 path TEXT NOT NULL,kind TEXT NOT NULL,title TEXT NOT NULL,level TEXT NOT NULL,locator TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS pointer_chunks_file ON pointer_chunks(source,path);
CREATE VIRTUAL TABLE IF NOT EXISTS pointer_fts USING fts5(chunk_id UNINDEXED,title,body);
CREATE TABLE IF NOT EXISTS shown_pointers(client TEXT NOT NULL,session_id TEXT NOT NULL,
 locator TEXT NOT NULL,shown_at TEXT NOT NULL DEFAULT (datetime('now')),
 PRIMARY KEY(client,session_id,locator));
CREATE TABLE IF NOT EXISTS batch_link_candidates(batch_id TEXT NOT NULL,record_id TEXT NOT NULL,
 PRIMARY KEY(batch_id,record_id));
"""
# records_fts rows without a record, and records without a records_fts row. NOT IN builds one
# temporary index per side, so both stay near-linear (record_id is UNINDEXED in the FTS table).
RECORDS_FTS_ORPHANS = (
    "SELECT COUNT(*) FROM records_fts WHERE record_id NOT IN (SELECT record_id FROM records)"
)
RECORDS_FTS_MISSING = (
    "SELECT COUNT(*) FROM records WHERE record_id NOT IN (SELECT record_id FROM records_fts)"
)
# Set once records_fts holds every record; the triggers above keep it in sync from then on.
RECORDS_FTS_BACKFILLED = "records_fts_backfilled"
# Derived search tables forget empties (rebuilt from the scrubbed files and later prompts).
POINTER_TABLES = ("pointer_files", "pointer_chunks", "pointer_fts", "shown_pointers")


RECORD_COLUMNS = ("content_key", "subject_key", "valid_from", "valid_to")
# Created by the v4 migration (not SCHEMA): SCHEMA runs outside the migration transaction,
# so a table created there would survive a rolled-back upgrade.
FORGET_LOG = (
    "CREATE TABLE IF NOT EXISTS forget_log(target_id TEXT NOT NULL,forgotten_at TEXT NOT NULL)"
)
V4_INDEXES = (
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS records_content_key ON records(content_key) "
        "WHERE content_key IS NOT NULL AND valid_to IS NULL"
    ),
    (
        "CREATE UNIQUE INDEX IF NOT EXISTS records_current_subject ON records(subject_key) "
        "WHERE subject_key IS NOT NULL AND valid_to IS NULL"
    ),
    "CREATE INDEX IF NOT EXISTS records_kind_current ON records(kind) WHERE valid_to IS NULL",
)


class MigrationError(sqlite3.DatabaseError):
    """A schema upgrade was aborted or rolled back; the store was left as it was.

    ``backup_ok`` is True when a verified pre-upgrade backup was in place before the failure.
    """

    def __init__(self, message: str, *, backup_ok: bool = False) -> None:
        super().__init__(message)
        self.backup_ok = backup_ok


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def evidence_list(raw: Any) -> list[str] | None:
    """The stored evidence list, or None when it is not a JSON list of ids (never merged)."""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return value


def _merge_exact_duplicates(db: sqlite3.Connection) -> dict[str, Any]:
    """Key every keyable record; fold current exact duplicates into the oldest current row.

    Nothing is deleted: a duplicate is closed as superseded and its evidence is appended to the
    keeper's. Rows with empty text, malformed evidence or a dispute keep a NULL key, stay as
    they are and are reported. Rows with an unknown date sort after every dated row.
    """
    keepers: dict[str, tuple[str, list[str], str]] = {}
    merged: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    pending = db.execute(
        "SELECT record_id,kind,body,status,source_event_ids,subject_key,valid_from,valid_to "
        "FROM records WHERE content_key IS NULL "
        "ORDER BY COALESCE(created_at,valid_from) IS NULL,COALESCE(created_at,valid_from),rowid"
    ).fetchall()
    for row in pending:
        record_id = row["record_id"]
        body = row["body"]
        if row["status"] == "disputed":
            # A merge would resolve the dispute silently: keeper or duplicate, leave it alone.
            skipped.append({"record_id": record_id, "reason": "disputed"})
            continue
        if not isinstance(body, str) or not normalise(body):
            skipped.append({"record_id": record_id, "reason": "empty_text"})
            continue
        cited = evidence_list(row["source_event_ids"])
        if cited is None:
            skipped.append({"record_id": record_id, "reason": "malformed_evidence"})
            continue
        key = content_key(row["kind"], body, row["subject_key"])
        current = row["valid_to"] is None
        keeper = keepers.get(key) if current else None
        if keeper is None:
            db.execute("UPDATE records SET content_key=? WHERE record_id=?", (key, record_id))
            if current:
                keepers[key] = (record_id, cited, row["status"])
            continue
        keeper_id, keeper_cited, keeper_status = keeper
        union = list(dict.fromkeys([*keeper_cited, *cited]))
        level = better_level(keeper_status, row["status"])
        db.execute(
            "UPDATE records SET source_event_ids=?,status=? WHERE record_id=?",
            (json_text(union), level, keeper_id),
        )
        db.execute(
            "UPDATE records SET content_key=?,status='superseded',superseded_by=?,valid_to=? "
            "WHERE record_id=?",
            (key, keeper_id, row["valid_from"], record_id),
        )
        keepers[key] = (keeper_id, union, level)
        merged.append(
            {
                "record_id": record_id,
                "merged_into": keeper_id,
                "previous_status": row["status"],
                "keeper_previous_status": keeper_status,
            }
        )
    return {
        "merged_count": len(merged),
        "merged": merged[:REPORT_ID_LIMIT],
        "skipped_count": len(skipped),
        "skipped": skipped[:REPORT_ID_LIMIT],
        "truncated": max(len(merged), len(skipped)) > REPORT_ID_LIMIT,
    }


def _migrate_v4(db: sqlite3.Connection) -> None:
    """Memory quality (spec §5): content keys, subject validity, quarantine.

    Runs inside the caller's write transaction, so any failure rolls all of it back.
    """
    have = _columns(db, "records")
    for column in RECORD_COLUMNS:
        if column not in have:
            db.execute(f"ALTER TABLE records ADD COLUMN {column} TEXT")
    if "quarantined" not in _columns(db, "events"):
        db.execute("ALTER TABLE events ADD COLUMN quarantined INTEGER NOT NULL DEFAULT 0")
    db.execute(FORGET_LOG)
    db.execute(
        "UPDATE records SET valid_from=COALESCE(created_at,?) WHERE valid_from IS NULL",
        (utc_now(),),
    )
    db.execute(
        "UPDATE records SET valid_to=valid_from WHERE valid_to IS NULL "
        "AND status IN ('superseded','retracted')"
    )
    report = _merge_exact_duplicates(db)
    for statement in V4_INDEXES:
        db.execute(statement)
    db.execute(
        "INSERT INTO metadata(key,value) VALUES('migration_v4',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json_text(report),),
    )


def _store_path(root: Path) -> Path:
    return root / ".project-memory" / "memory.sqlite"


def _backup_path(path: Path) -> Path:
    return path.with_suffix(f".pre-v{SCHEMA_VERSION}.sqlite")


def _marker_path(path: Path) -> Path:
    return path.parent / MIGRATION_MARKER


def _stored_version(path: Path) -> int | None:
    """The store's schema version, read through a read-only connection; None when unknown.

    Creates and changes nothing, so it is safe beside the fingerprint and under a fast fail.
    Even mode=ro creates an empty -wal on a WAL store without sidecars; with no -wal file the
    main file holds every committed transaction, so it is read as immutable (no sidecars).
    A store without a schema_migrations table predates versioning: version 0, as `_open`
    treats it.
    """
    try:
        with contextlib.closing(sqlite3.connect(_no_sidecar_uri(path), uri=True)) as db:
            if not _has_migrations_table(db):
                return 0
            row = db.execute("SELECT COALESCE(MAX(version),0) FROM schema_migrations").fetchone()
            return int(row[0])
    except sqlite3.Error:
        return None


def _has_migrations_table(db: sqlite3.Connection) -> bool:
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
    )


class StoreMissingError(sqlite3.OperationalError):
    """A read-only open of a project whose memory store does not exist."""


class StoreVersionError(ValueError):
    """A current_only read-only open of a store at another schema version (never migrated)."""

    def __init__(self, message: str, version: int):
        super().__init__(message)
        self.version = version


def _no_sidecar_uri(path: Path) -> str:
    """A read-only URI that creates no -wal/-shm file: immutable while no -wal file exists."""
    wal_exists = Path(f"{path}-wal").exists()
    return path.absolute().as_uri() + ("?mode=ro" if wal_exists else "?mode=ro&immutable=1")


def connect_read_only(
    root: Path, current_only: bool = False, no_sidecars: bool = False, timeout: float = 1.0
) -> sqlite3.Connection:
    """A mode=ro connection to an existing store: never creates, migrates or writes it.

    current_only refuses (StoreVersionError, a ValueError) a store that is not at
    SCHEMA_VERSION, for readers that must not run a migration on someone else's behalf; a
    store whose version cannot be read raises sqlite3.DatabaseError. no_sidecars also creates no
    -wal/-shm file (see _stored_version), for readers that must leave the folder untouched.
    A missing store raises StoreMissingError (an sqlite3.OperationalError, as SQLite's own).
    timeout is how long a query waits for a locked store (company sibling reads wait less).
    """
    path = _store_path(root)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Project memory storage cannot be a symlink")
    if not path.exists():
        raise StoreMissingError("unable to open database file: the store does not exist")
    if current_only:
        version = _stored_version(path)
        if version is None:  # the version table could not be read: not a version question
            raise sqlite3.DatabaseError("Project memory store schema version is unreadable")
        if version != SCHEMA_VERSION:
            raise StoreVersionError(
                "Project memory store is not at the current schema version", version
            )
    uri = _no_sidecar_uri(path.resolve()) if no_sidecars else path.resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=timeout)
    db.row_factory = sqlite3.Row
    return db


class ReadOnlyStores:
    """An engine-like `connect(project_id)` over read-only connections to known stores.

    Lets engine-shaped readers (search, counts) run without the writable engine.connect, which
    creates and migrates. Each `connect` yields a fresh connection and closes it afterwards.
    """

    def __init__(
        self, roots: dict[str, Path], current_only: bool = False, no_sidecars: bool = False
    ):
        self.roots = dict(roots)
        self.current_only = current_only
        self.no_sidecars = no_sidecars

    def project_root(self, project_id: str) -> Path:
        if project_id not in self.roots:
            raise ValueError("Read-only fallback project mismatch")
        return self.roots[project_id]

    @contextlib.contextmanager
    def connect(self, project_id: str) -> Iterator[sqlite3.Connection]:
        database = connect_read_only(
            self.project_root(project_id), self.current_only, self.no_sidecars
        )
        try:
            yield database
        finally:
            database.close()


def _already_upgraded(path: Path) -> bool:
    return (_stored_version(path) or 0) >= SCHEMA_VERSION


def _file_fingerprint(path: Path) -> list[int] | None:
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return None
    return [info.st_size, info.st_mtime_ns]


def store_fingerprint(root: Path) -> list[list[int] | None]:
    """Size and mtime of a project's store and its WAL; equal before and after a read means
    no write landed during it."""
    return _store_fingerprint(_store_path(root))


def _store_fingerprint(path: Path) -> list[list[int] | None]:
    """Size and mtime of the store and its WAL: any committed write changes one of them.

    Taken only while no connection of ours is open: opening a WAL store creates sidecar files.
    """
    return [_file_fingerprint(path), _file_fingerprint(Path(f"{path}-wal"))]


def migration_failure(root: Path) -> dict[str, Any] | None:
    """The recorded failed upgrade of this store, or None (shared by connect and doctor).

    ``active`` means connect will not retry: the cooldown has not passed and the store has not
    changed since the failure. An unreadable marker is ignored, so it can never block a store;
    one dated in the future (beyond clock skew) is invalid and removed.
    """
    path = _store_path(root)
    marker = _marker_path(path)
    try:
        recorded = json.loads(marker.read_text())
        at = datetime.fromisoformat(recorded["at"])
        retry_after = at + timedelta(seconds=MIGRATION_COOLDOWN_SECONDS)
        now = datetime.now(at.tzinfo)
        active_window = now < retry_after if at.tzinfo else False
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(recorded, dict):
        return None
    if at.tzinfo and at > now + timedelta(seconds=MARKER_CLOCK_SKEW_SECONDS):
        marker.unlink(missing_ok=True)
        return None
    store_changed = recorded.get("store_fingerprint") != _store_fingerprint(path)
    backup = _backup_path(path)
    return {
        "cause": recorded.get("cause"),
        "at": recorded["at"],
        "retry_after": retry_after.isoformat(),
        "store_changed": store_changed,
        "active": active_window and not store_changed,
        "marker": str(marker),
        "backup": str(backup),
        "backup_exists": backup.is_file(),
        "backup_fingerprint": recorded.get("backup_fingerprint"),
    }


def _record_failure(path: Path, error: MigrationError) -> None:
    """Remember a deterministic failure so the next connects fail fast instead of retrying."""
    cause = error.__cause__ or error
    if isinstance(cause, sqlite3.OperationalError) and any(
        word in str(cause).lower() for word in ("locked", "busy")
    ):
        return  # Lock contention is transient: the next connect may simply retry.
    if _already_upgraded(path):
        return  # Another process upgraded it meanwhile: this failure blocks nothing.
    marker = {
        "cause": f"{type(cause).__name__}: {cause}",
        "at": utc_now(),
        "store_fingerprint": _store_fingerprint(path),
        "backup_fingerprint": _file_fingerprint(_backup_path(path)) if error.backup_ok else None,
        "schema_version": SCHEMA_VERSION,
    }
    with contextlib.suppress(OSError, ValueError):
        atomic_write(_marker_path(path), json_text(marker))


def _remove_stale_partials(path: Path) -> None:
    """Remove staging copies abandoned by a killed process: exact pattern, this folder only."""
    cutoff = time.time() - PARTIAL_MAX_AGE_SECONDS
    for stale in path.parent.glob(_backup_path(path).name + ".*.partial"):
        with contextlib.suppress(OSError):
            info = stale.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                stale.unlink()


def _counts_match(source: sqlite3.Connection, target: sqlite3.Connection) -> bool:
    tables = [
        row[0]
        for row in source.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    for table in tables:
        quoted = '"' + table.replace('"', '""') + '"'
        count = f"SELECT COUNT(*) FROM {quoted}"
        if source.execute(count).fetchone()[0] != target.execute(count).fetchone()[0]:
            return False
    return True


def _backup_matches(source: sqlite3.Connection, target: sqlite3.Connection) -> bool:
    """The copy passes an integrity check and holds as many rows as the source, table by table."""
    if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        return False
    return _counts_match(source, target)


def _backup_reusable(db: sqlite3.Connection, path: Path, failure: dict[str, Any] | None) -> bool:
    """Whether the backup verified by the failed attempt still is a pre-upgrade copy of the store.

    Only when the store is unchanged since that failure (same fingerprint), the backup file is
    the very file then verified (same fingerprint), it is still below v4 and its row counts
    match. Anything else, including any error, means copy again.
    """
    if not failure or failure["store_changed"] or not failure["backup_fingerprint"]:
        return False
    backup = _backup_path(path)
    if _file_fingerprint(backup) != failure["backup_fingerprint"]:
        return False
    try:
        with contextlib.closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as copy:
            version = copy.execute("SELECT COALESCE(MAX(version),0) FROM schema_migrations")
            return bool(version.fetchone()[0] < SCHEMA_VERSION and _counts_match(db, copy))
    except sqlite3.Error:
        return False


def _write_verified_backup(db: sqlite3.Connection, path: Path) -> None:
    """Copy the store to a private staging file, verify it, then atomically publish it."""
    backup_path = _backup_path(path)
    # Unique per caller (mode 0600): concurrent connects must not share a staging file.
    handle, name = tempfile.mkstemp(
        prefix=backup_path.name + ".", suffix=".partial", dir=path.parent
    )
    os.close(handle)
    staging = Path(name)
    try:
        with contextlib.closing(sqlite3.connect(staging)) as target:
            db.backup(target)
            if not _backup_matches(db, target):
                raise sqlite3.DatabaseError("the backup copy failed verification")
        os.replace(staging, backup_path)
    finally:
        staging.unlink(missing_ok=True)


def _backup_before_upgrade(
    db: sqlite3.Connection, path: Path, failure: dict[str, Any] | None
) -> None:
    """Refuse a future store and back up an older one before any change.

    The version check and the copy read one snapshot (a single read transaction), so a store
    another process upgraded meanwhile is never saved as the pre-upgrade copy. A read rather
    than a write transaction: sqlite3's backup() spins forever on a source holding the write
    lock. A retry after a failed attempt reuses that attempt's backup when still valid.
    """
    db.execute("BEGIN")
    try:
        version = db.execute("SELECT COALESCE(MAX(version),0) FROM schema_migrations").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise ValueError("Unsupported future schema version")
        if version < SCHEMA_VERSION:
            _remove_stale_partials(path)
            if _backup_reusable(db, path, failure):
                return
            try:
                _write_verified_backup(db, path)
            except (OSError, sqlite3.Error) as exc:
                raise MigrationError(
                    f"Backup before the schema v{SCHEMA_VERSION} upgrade failed; the upgrade "
                    f"was aborted and the store was left unchanged at v{version}: {exc}"
                ) from exc
    finally:
        db.rollback()


def connect(root: Path) -> sqlite3.Connection:
    path = _store_path(root)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Project memory storage cannot be a symlink")
    failure = migration_failure(root)
    if failure and failure["active"] and _already_upgraded(path):
        # A stale marker (another process has upgraded the store since): drop it, open normally.
        _marker_path(path).unlink(missing_ok=True)
        failure = None
    if failure and failure["active"]:
        # Fail fast and cheaply: no backup, no migration, no read-write connection until due.
        raise MigrationError(
            f"The schema v{SCHEMA_VERSION} upgrade failed at {failure['at']} "
            f"({failure['cause']}). The store was left unchanged; pre-upgrade backup: "
            f"{failure['backup']}. It is retried automatically after {failure['retry_after']} "
            f"or as soon as the store changes; to retry now, remove {failure['marker']}.",
            backup_ok=bool(failure["backup_fingerprint"]),
        )
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        _open(db, path, failure)
    except BaseException as exc:
        if db.in_transaction:
            db.rollback()
        db.close()
        if isinstance(exc, MigrationError):
            _record_failure(path, exc)  # After close, so the fingerprint sees the settled files.
        raise
    _marker_path(path).unlink(missing_ok=True)
    path.chmod(0o600)
    return db


def rebuild_records_fts(db: sqlite3.Connection) -> None:
    """Refill records_fts from records, one row per record.

    FTS5's own 'rebuild' command only re-indexes the rows records_fts already holds, so it
    cannot add a missing record or drop an orphan row; this does both. The caller commits.
    """
    db.execute("DELETE FROM records_fts")
    db.execute(
        "INSERT INTO records_fts(record_id,title,body) "
        "SELECT record_id,COALESCE(title,''),body FROM records"
    )


def records_fts_in_step(db: sqlite3.Connection) -> bool:
    """No record missing from records_fts and no records_fts row without a record."""
    missing = db.execute(RECORDS_FTS_MISSING).fetchone()[0]
    orphans = db.execute(RECORDS_FTS_ORPHANS).fetchone()[0]
    return not missing and not orphans


def _backfill_records_fts(db: sqlite3.Connection) -> None:
    """Fill the derived records_fts once, for stores written before its triggers existed.

    Runs under the caller's write lock; one indexed lookup when already done. A failure only
    leaves the search table unavailable (rolled back, retried on a later connect): opening the
    store never depends on a derived index.
    """
    if db.execute("SELECT 1 FROM metadata WHERE key=?", (RECORDS_FTS_BACKFILLED,)).fetchone():
        return
    db.execute("SAVEPOINT records_fts_backfill")
    try:
        rebuild_records_fts(db)
        db.execute("INSERT INTO metadata(key,value) VALUES(?,'1')", (RECORDS_FTS_BACKFILLED,))
    except sqlite3.Error as error:
        try:
            db.execute("ROLLBACK TO records_fts_backfill")
        except sqlite3.Error:
            # SQLite already rolled the whole transaction back (no savepoint left): the
            # original error is the real cause, not "no such savepoint".
            raise error from None
    db.execute("RELEASE records_fts_backfill")


def purge_derived_search(db: sqlite3.Connection) -> bool:
    """Forget's sweep of derived search state; True when nothing outlives its record.

    Drops records_fts rows whose record is gone (the triggers normally leave none), empties
    the pointer index and the shown set, then merges both FTS indexes so deleted terms leave
    their shadow segments too (VACUUM afterwards frees the pages).
    """
    db.execute("DELETE FROM records_fts WHERE record_id NOT IN (SELECT record_id FROM records)")
    for table in POINTER_TABLES:
        db.execute(f"DELETE FROM {table}")  # Fixed table names, never input.
    db.execute("INSERT INTO records_fts(records_fts) VALUES('optimize')")
    db.execute("INSERT INTO pointer_fts(pointer_fts) VALUES('optimize')")
    orphans = db.execute(RECORDS_FTS_ORPHANS).fetchone()[0]
    return not orphans


def _open(db: sqlite3.Connection, path: Path, failure: dict[str, Any] | None) -> None:
    existing = _has_migrations_table(db)
    if existing:
        _backup_before_upgrade(db, path, failure)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    db.execute("BEGIN IMMEDIATE")
    _backfill_records_fts(db)
    columns = _columns(db, "extraction_chunks")
    if "offset_bytes" not in columns or "total_bytes" not in columns:
        for column in ("offset_bytes", "total_bytes"):
            if column not in columns:
                db.execute(f"ALTER TABLE extraction_chunks ADD COLUMN {column} INTEGER")
        offsets: dict[str, int] = {}
        for row in db.execute(
            "SELECT c.chunk_id,c.event_id,c.body,length(CAST(e.body AS BLOB)) AS total "
            "FROM extraction_chunks c JOIN events e USING(event_id) ORDER BY c.rowid"
        ).fetchall():
            offset = offsets.get(row["event_id"], 0)
            db.execute(
                "UPDATE extraction_chunks SET offset_bytes=?,total_bytes=? WHERE chunk_id=?",
                (offset, row["total"], row["chunk_id"]),
            )
            offsets[row["event_id"]] = offset + len(row["body"].encode())
    # Re-checked under the write lock: a concurrent connect may have upgraded meanwhile.
    # 4 is deliberately literal, not SCHEMA_VERSION: this gate asks "has the v4 migration been
    # applied?". Tied to SCHEMA_VERSION, a later v5 bump would re-run _migrate_v4 on v4 stores.
    upgrading = not db.execute("SELECT 1 FROM schema_migrations WHERE version>=4").fetchone()
    try:
        if upgrading:
            _migrate_v4(db)
        db.execute(
            "INSERT OR IGNORE INTO schema_migrations VALUES(?,datetime('now'))", (SCHEMA_VERSION,)
        )
        db.commit()
    except Exception as exc:
        if not upgrading:
            raise
        db.rollback()
        raise MigrationError(
            f"The schema v{SCHEMA_VERSION} upgrade failed and was rolled back; "
            f"the store was left unchanged: {exc}",
            backup_ok=bool(existing),
        ) from exc


def increment_revision(db: sqlite3.Connection) -> None:
    db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")


def load_state(db: sqlite3.Connection, key: str, tolerant: bool = False) -> Any:
    """The JSON value kept in sync_state under key; None when absent.

    tolerant: unparseable JSON or a non-object value also reads as None.
    """
    row = db.execute("SELECT cursor FROM sync_state WHERE source_id=?", (key,)).fetchone()
    if not (row and row[0]):
        return None
    try:
        value = json.loads(row[0])
    except (ValueError, TypeError):
        if tolerant:
            return None
        raise
    return value if not tolerant or isinstance(value, dict) else None


def save_state(db: sqlite3.Connection, key: str, value: Any, status: str) -> None:
    """Store value as JSON under key in sync_state; None deletes the entry."""
    if value is None:
        db.execute("DELETE FROM sync_state WHERE source_id=?", (key,))
        return
    db.execute(
        "INSERT INTO sync_state(source_id,cursor,status) VALUES(?,?,?) "
        "ON CONFLICT(source_id) DO UPDATE SET cursor=excluded.cursor,status=excluded.status",
        (key, json.dumps(value), status),
    )
