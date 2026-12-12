"""Local consistent SQLite snapshots and explicit non-overwriting restoration."""

import hashlib
import json
import shutil
import sqlite3
import tempfile
import uuid
from pathlib import Path
from typing import Any

from .storage import MIGRATION_MARKER


def _check_tree(root: Path) -> None:
    if root.is_symlink() or any(path.is_symlink() for path in root.rglob("*")):
        raise ValueError("Memory snapshots must not contain symbolic links")


def _copy_content(source: Path, target: Path) -> None:
    for child in source.iterdir():
        if child.name in (
            "backups",
            "backup-manifest.json",
            "memory.sqlite",
            "memory.sqlite-wal",
            "memory.sqlite-shm",
            MIGRATION_MARKER,  # Local retry state of this store, never of a copy.
        ):
            continue
        dest = target / child.name
        if child.is_dir():
            shutil.copytree(child, dest)
        else:
            shutil.copy2(child, dest)


def _private(root: Path) -> None:
    root.chmod(0o700)
    for path in root.rglob("*"):
        path.chmod(0o700 if path.is_dir() else 0o600)


def backup(engine: Any, project_id: str) -> dict[str, Any]:
    """Copy SQLite through its online-backup API, including committed WAL data.

    Database and its metadata tables form the authoritative consistent snapshot.
    Filesystem projections are copied as rebuildable views, not a transactional
    database/filesystem generation. Backups are excluded to prevent recursion.
    """
    memory = engine.project_root(project_id) / ".project-memory"
    _check_tree(memory)
    backups = memory / "backups"
    backups.mkdir(mode=0o700, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=backups))
    try:
        source = engine.connect(project_id)
        try:
            with sqlite3.connect(staging / "memory.sqlite") as target:
                source.backup(target)
        finally:
            source.close()
        _copy_content(memory, staging)
        manifest = {
            "project_id": project_id,
            "format_version": 1,
            "sha256": {
                str(p.relative_to(staging)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in staging.rglob("*")
                if p.is_file()
            },
            "projections": "rebuildable-filesystem-copy",
        }
        (staging / "backup-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        _private(staging)
        path = backups / str(uuid.uuid4())
        staging.rename(path)
        return {"path": str(path), "project_id": project_id}
    except BaseException:
        shutil.rmtree(staging)
        raise


def restore(backup_path: Path, target_memory_dir: Path) -> dict[str, Any]:
    """Restore into a new memory directory only; registration is a separate action."""
    backup_path, target_memory_dir = Path(backup_path), Path(target_memory_dir)
    if target_memory_dir.exists() or target_memory_dir.is_symlink():
        raise FileExistsError(target_memory_dir)
    if target_memory_dir.resolve().is_relative_to(backup_path.resolve()):
        raise ValueError("Restore target must not be inside the backup snapshot")
    if not backup_path.is_dir():
        raise ValueError("Backup must be a snapshot directory")
    _check_tree(backup_path)
    manifest_path = backup_path / "backup-manifest.json"
    if not manifest_path.is_file():
        raise ValueError("Backup checksum manifest missing")
    manifest = json.loads(manifest_path.read_text())
    checksums = manifest.get("sha256", {})
    if not checksums or manifest.get("format_version") != 1:
        raise ValueError("Unsupported backup checksum manifest")
    for relative, expected in checksums.items():
        candidate = backup_path / relative
        if not candidate.resolve().is_relative_to(backup_path.resolve()) or not candidate.is_file():
            raise ValueError("Backup checksum path missing or invalid")
        if hashlib.sha256(candidate.read_bytes()).hexdigest() != expected:
            raise ValueError("Backup checksum mismatch")
    database = backup_path / "memory.sqlite"
    if not database.is_file():
        raise ValueError("Backup database is missing")
    with sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("Backup database integrity check failed")
        db.execute("SELECT event_id FROM events LIMIT 1")
    if not (backup_path / "project.json").is_file():
        raise ValueError("Backup identity metadata is missing")
    target_memory_dir.mkdir(mode=0o700)  # Atomic refusal if another caller created it.
    try:
        _copy_content(backup_path, target_memory_dir)
        shutil.copy2(database, target_memory_dir / "memory.sqlite")
        _private(target_memory_dir)
    except BaseException:
        shutil.rmtree(target_memory_dir)
        raise
    return {"path": str(target_memory_dir)}
