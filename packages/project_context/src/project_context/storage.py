"""Project-owned SQLite storage. Schema is shared with operations and projections."""

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 3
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
"""


def connect(root: Path) -> sqlite3.Connection:
    path = root / ".project-memory" / "memory.sqlite"
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Project memory storage cannot be a symlink")
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    existing = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if existing:
        version = db.execute("SELECT COALESCE(MAX(version),0) FROM schema_migrations").fetchone()[0]
        if version > SCHEMA_VERSION:
            db.close()
            raise ValueError("Unsupported future schema version")
        if version < SCHEMA_VERSION:
            backup_path = path.with_suffix(f".pre-v{SCHEMA_VERSION}.sqlite")
            with sqlite3.connect(backup_path) as backup:
                db.backup(backup)
            backup_path.chmod(0o600)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    db.execute("BEGIN IMMEDIATE")
    columns = {row[1] for row in db.execute("PRAGMA table_info(extraction_chunks)")}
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
    db.execute(
        "INSERT OR IGNORE INTO schema_migrations VALUES(?,datetime('now'))", (SCHEMA_VERSION,)
    )
    db.commit()
    path.chmod(0o600)
    return db


def increment_revision(db: sqlite3.Connection) -> None:
    db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")
