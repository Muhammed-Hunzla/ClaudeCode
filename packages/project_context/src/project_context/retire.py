"""Retire a project: unregister it and move its store aside, never deleting it (ADR 0014).

User-run through `project-context retire <project> [--yes]`; the command guard blocks the
--yes form for agents (command_guard.REWRITING_COMMANDS). Without --yes it only previews: root,
events, records, bound sessions, store size and the registered projects inside the root.
With --yes it refuses a store another session is writing (slim's write-lock probe), takes a
snapshot (operations.backup) and refuses if that fails, removes the registry row and every
session binding of the project (put back if the move fails), then moves
`<root>/.project-memory` to `<root>/_to_delete/project-memory-retired-<UTC time>` (created as
needed, and git-ignored when the root is a repository). Nothing is deleted.
The project identity file moves with the store, so registering the same root again later
creates a fresh project.
"""

from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .identity import ensure_ignored
from .models import apply_command
from .slim import begin_write, connect_unless_busy, store_bytes

TRASH = "_to_delete"
RETIRED_PREFIX = "project-memory-retired-"


def _destination(trash: Path) -> Path:
    """A retired-store folder name in `trash` that does not exist yet."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    candidate = trash / f"{RETIRED_PREFIX}{stamp}"
    suffix = 2
    while candidate.exists():
        candidate = trash / f"{RETIRED_PREFIX}{stamp}-{suffix}"
        suffix += 1
    return candidate


def _preview(engine: Any, project_id: str) -> dict[str, Any]:
    root = engine.project_root(project_id)
    with closing(connect_unless_busy(engine, project_id)) as db:
        events = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        records = db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    children = [
        {"project_id": p["project_id"], "name": p["name"], "root": p["root"]}
        for p in engine.projects()
        if root in Path(p["root"]).parents
    ]
    return {
        "project_id": project_id,
        "root": str(root),
        "events": events,
        "records": records,
        "bindings": engine.project_bindings(project_id),
        "store_bytes": store_bytes(engine, project_id),
        "child_projects": children,
    }


def retire(engine: Any, project_id: str, dry_run: bool = True) -> dict[str, Any]:
    """Preview (dry run) or retire the project; see the module docstring."""
    from .operations import backup

    result = _preview(engine, project_id)
    result["dry_run"] = dry_run
    if dry_run:
        return result
    root = Path(result["root"])
    memory = root / ".project-memory"
    trash = root / TRASH
    if trash.is_symlink() or (trash.exists() and not trash.is_dir()):
        raise ValueError(f"{trash} must be a real folder; retire changed nothing.")
    with closing(connect_unless_busy(engine, project_id)) as db:
        begin_write(db)  # a busy store is refused before the backup is taken
        db.rollback()
    try:
        snapshot = Path(backup(engine, project_id)["path"])
    except Exception as exc:
        raise RuntimeError(
            f"Backup before retire failed ({type(exc).__name__}); retire changed nothing."
        ) from exc
    trash.mkdir(mode=0o700, exist_ok=True)
    if (root / ".git").exists():  # a plain folder (a container) gets no .gitignore
        ensure_ignored(root, f"/{TRASH}/")
    destination = _destination(trash)
    # Unregister first: no hook can then resolve the project to a store that is moving.
    removed = engine.unregister(project_id)
    try:
        memory.rename(destination)
    except OSError:
        engine.restore(removed)  # the store stayed: the project stays registered
        raise
    result["bindings_removed"] = len(removed["bindings"])
    result["moved_to"] = str(destination)
    result["backup"] = str(destination / snapshot.relative_to(memory))
    return result


def report(project_id: str, result: dict[str, Any], any_space: bool = False) -> str:
    """One readable line for the person running retire (stdout stays JSON)."""
    children = len(result["child_projects"])
    inside = f"; {children} registered project(s) inside it stay registered" if children else ""
    if result["dry_run"]:
        return (
            f"Preview (nothing changed): retire would unregister {result['root']} "
            f"({result['events']} events, {result['records']} records, {result['bindings']} "
            f"bound sessions, {result['store_bytes']} store bytes){inside}. Its store moves to "
            f"{TRASH}/, never deleted. To apply (a backup is taken first), run: "
            + apply_command("retire", project_id, any_space=any_space)
        )
    return (
        f"Retired {project_id}: unregistered, {result['bindings_removed']} session binding(s) "
        f"removed; store moved to {result['moved_to']} (backup snapshot inside it){inside}. "
        "Registering the same root again creates a fresh project."
    )
