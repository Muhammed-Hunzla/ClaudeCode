"""Deterministic per-turn session log and the daily note rendered from it (no model calls)."""

import json
import sqlite3
import subprocess
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from . import git_tools, storage, verify_gate
from .fs_safety import inside
from .ingest import keyed, keyed_pair, redact_secrets

MAX_COMMITS = 50
MAX_LISTED_FILES = 8
MAX_ROWS_PER_DAY = 200  # session lines in one daily note; the rest is a "+N more" line
MAX_DONE_LINES = 200  # Done lines in one daily note
MAX_NOTE_BYTES = 64 * 1024  # read from each resume note
NO_TURN = "-"  # turn id when neither the snapshot nor the payload has one
_GIT_TIMEOUT = 3  # record_turn runs on the hook path


def _now() -> str:
    """UTC time at microsecond width: it orders rows within one second."""
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _table(db: sqlite3.Connection) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS session_log(client TEXT,session_id TEXT,turn_id TEXT,"
        "logged_at TEXT,space TEXT,project_id TEXT,branch TEXT,head TEXT,changed_paths TEXT,"
        "new_commits TEXT,verify_result TEXT,resume_updated INTEGER,updated_at TEXT,"
        "PRIMARY KEY(client,session_id,turn_id))"
    )
    columns = {row[1] for row in db.execute("PRAGMA table_info(session_log)")}
    if "updated_at" not in columns:  # a table created before the column existed
        try:
            db.execute("ALTER TABLE session_log ADD COLUMN updated_at TEXT")
        except sqlite3.OperationalError as error:
            if "duplicate column" not in str(error).lower():  # another process added it first
                raise
        db.execute("UPDATE session_log SET updated_at=logged_at WHERE updated_at IS NULL")


def pinned(engine: Any, project: str, client: str, session: str) -> Any | None:
    """The space pinned for this session at SessionStart; None without one or without spaces.

    An invalid pin comes back as its walled `invalid:*` space (see `sealed`).
    """
    try:
        from . import spaces
    except ImportError:
        return None
    return spaces.pinned_space(engine, project, client, session)


def sealed(space: Any) -> bool:
    from . import retrieval

    return bool(retrieval.sealed(space))


def space_id(engine: Any, project: str, client: str, session: str) -> str:
    """Id of the session's pinned space; `unknown` without a pin or without spaces.

    The pin alone decides: a session's cwd or project folder never picks its space. A turn of
    an unpinned session is logged as `unknown` and never rendered into a space's daily note
    (the personal note only counts such turns).
    """
    try:
        space = pinned(engine, project, client, session)
    except (OSError, ValueError, sqlite3.Error):  # an unreadable pin store degrades to unknown
        return "unknown"
    return str(space.id) if space is not None else "unknown"


def new_commits(root: Path, start: str | None) -> list[str]:
    """Short ids of commits made on top of start, newest first (at most MAX_COMMITS).

    Empty when git fails or times out: an unknown history is never an error here.
    """
    if not start:
        return []
    try:
        result = git_tools.run(
            root,
            "log",
            "--format=%h",
            f"-{MAX_COMMITS}",
            f"{start}..HEAD",
            "--",
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return result.stdout.split() if result.returncode == 0 else []


def _changed(root: Path, snapshot: dict[str, Any]) -> list[str]:
    try:
        return verify_gate.changed_paths(root, snapshot, timeout=_GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError, KeyError):
        return []


def record_turn(
    engine: Any,
    project: str,
    client: str,
    session: str,
    payload: dict[str, Any],
    verify_result: str | None,
    resume_updated: bool,
    changed: list[str] | None = None,
) -> None:
    """Log this turn: changed paths (names only), new commits, verify result, resume flag.

    `changed` is this Stop's verify_gate.changed_paths when the caller already has it.

    Known limitation: without a turn snapshot or payload turn id (a non-git project), every Stop
    of the session shares the sentinel turn `-`, so they collapse into one row that holds only
    the latest Stop's values.

    Nothing is logged for a session with an invalid (sealed) pin. Identity values and every
    text field pass through the same redaction as ingest; the session id is stored keyed.
    """
    space = space_id(engine, project, client, session)
    if space.startswith("invalid:"):
        return
    snapshot = verify_gate.turn_snapshot(engine, project, client, session) or {}
    root = Path(snapshot["root"]) if snapshot.get("root") else None
    turn = snapshot.get("turn") or payload.get("turn_id") or payload.get("prompt_id") or NO_TURN
    now = _now()
    row = (
        keyed(client),
        keyed(session),
        keyed(str(turn)),
        now,
        space,
        project,
        redact_secrets(git_tools.branch_label(root, timeout=_GIT_TIMEOUT, known_repo=True)),
        git_tools.head_sha(root, timeout=_GIT_TIMEOUT) if root else None,
        json.dumps(
            [
                redact_secrets(path)
                for path in (changed if changed is not None else _changed(root, snapshot))
            ]
            if root
            else []
        ),
        json.dumps(new_commits(root, snapshot.get("head")) if root else []),
        verify_result,
        int(resume_updated),
        now,
    )
    with engine.connect(project) as db:
        _table(db)
        # logged_at (the turn's first Stop) is kept, so a turn never moves to another day.
        # A later Stop of the same turn with no verify verdict (nothing new to check, e.g. a
        # CHANGELOG line after a pass) keeps the turn's earlier result.
        db.execute(
            "INSERT INTO session_log VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(client,session_id,turn_id) DO UPDATE SET updated_at=excluded.updated_at,"
            "space=excluded.space,branch=excluded.branch,head=excluded.head,"
            "changed_paths=excluded.changed_paths,new_commits=excluded.new_commits,"
            "verify_result=COALESCE(excluded.verify_result,session_log.verify_result),"
            "resume_updated=excluded.resume_updated",
            row,
        )


def last_turn(engine: Any, project: str, client: str, session: str) -> dict[str, Any] | None:
    with engine.connect(project) as db:
        _table(db)
        row = db.execute(
            "SELECT * FROM session_log WHERE client=? AND session_id=? "
            "ORDER BY updated_at DESC, rowid DESC LIMIT 1",
            keyed_pair(client, session),
        ).fetchone()
    return dict(row) if row else None


def _session_line(label: str, row: dict[str, Any]) -> str:
    changed = json.loads(row["changed_paths"] or "[]")
    commits = json.loads(row["new_commits"] or "[]")
    files = ", ".join(changed[:MAX_LISTED_FILES])
    if len(changed) > MAX_LISTED_FILES:
        files += f" (+{len(changed) - MAX_LISTED_FILES} more)"
    resume = "updated" if row["resume_updated"] else "not updated"
    line = (
        f"- {row['logged_at'][11:16]}Z · {label} · {row['branch']} · {row['client']} · "
        f"verify {row['verify_result'] or '-'} · resume {resume}"
    )
    if commits:
        line += f" · commits {', '.join(commits)}"
    if changed:
        line += f" · files {files}"
    return redact_secrets(line)


def read_note(note: Path) -> str:
    """At most MAX_NOTE_BYTES of the note, as text (undecodable bytes dropped)."""
    with note.open("rb") as handle:
        return handle.read(MAX_NOTE_BYTES).decode("utf-8", errors="ignore")


def _done_lines(root: Path, stamp: str, label: str) -> list[str]:
    """`Done` lines of the project's resume notes last changed on the given UTC day.

    Each note is redacted as a whole before it is split, so a multi-line secret (a key block)
    is replaced by one marker instead of leaking its body lines.
    """
    from . import continuity  # runtime import: continuity imports this module

    folder = root / ".project-memory" / "resume"
    notes = sorted(folder.glob("*.md")) if folder.is_dir() else []
    lines: list[str] = []
    for note in notes:
        if ".conflict-" in note.name or note.is_symlink() or not inside(note, root):
            continue
        try:
            touched = datetime.fromtimestamp(note.stat().st_mtime, UTC).date().isoformat()
            if touched != stamp:
                continue
            _, body = continuity.split_note(redact_secrets(read_note(note)))
        except OSError:
            continue
        done = continuity.section(body, "Done")
        if done:
            lines.append(redact_secrets(f"- {label} · {note.stem}:"))
            lines += [f"  {line}" for line in done.splitlines() if line.strip()]
    return lines


def _more(shown: list[str], total: int, cap: int, prefix: str) -> list[str]:
    """The first `cap` lines, then a `+N more` line when `total` exceeds the cap."""
    kept = shown[:cap]
    return kept + [f"{prefix}+{total - len(kept)} more"] if total > len(kept) else kept


def _day_rows(
    stores: Any, project_id: str, stamp: str, space: Any, room: int
) -> tuple[int, list[Any], int]:
    """(total, first `room` rows, unattributed count) of one member store, read-only.

    A store without a session_log table has no rows (nothing was logged there yet)."""
    with stores.connect(project_id) as db:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_log'"
        ).fetchone()
        if exists is None:
            return 0, [], 0
        day_rows = "FROM session_log WHERE substr(logged_at,1,10)=? AND space=?"
        total = db.execute(f"SELECT COUNT(*) {day_rows}", (stamp, str(space.id))).fetchone()[0]
        rows = db.execute(
            f"SELECT * {day_rows} ORDER BY logged_at, rowid LIMIT ?",
            (stamp, str(space.id), room),
        ).fetchall()
        unattributed = 0
        if space.kind == "personal":
            unattributed = db.execute(
                "SELECT COUNT(*) FROM session_log WHERE substr(logged_at,1,10)=? "
                "AND space='unknown'",
                (stamp,),
            ).fetchone()[0]
    return total, rows, unattributed


# render_daily stops opening member stores after this many seconds (it runs on the Stop hook).
DAILY_RENDER_SECONDS = 2.0


def render_daily(
    engine: Any,
    space: Any,
    day: date,
    seconds: float | None = DAILY_RENDER_SECONDS,
    project_id: str | None = None,
) -> Path:
    """Regenerate `<space>/notes/daily/YYYY-MM-DD.md` from the log and that day's resume notes.

    Only rows of this space's own projects, from sessions pinned to this space, are rendered
    (a project never leaks into another space's note). A sealed space renders nothing: the
    path is returned but no file is written. Raises OSError when the note path is unsafe (it
    resolves outside the space, or is a symlink).

    With `project_id` (the Stop hook passes the session's project) a personal note is that
    repo's own, in `<repo>/.project-memory/notes/daily/` (spaces.notes_space), and lists only
    that repo; a company note stays the shared one of its folder, listing every company repo.

    Bounded: at most MAX_ROWS_PER_DAY session lines and MAX_DONE_LINES Done lines, each followed
    by a `+N more` line. Turns of unpinned sessions (space `unknown`) are never rendered; the
    personal space's note only counts them, per project, without any content.
    """
    from . import (
        continuity,  # runtime import: continuity imports this module
        retrieval,
        spaces,
    )

    per_repo = project_id is not None and space.kind == "personal"
    folder = spaces.notes_space(space, engine.project_root(project_id)) if per_repo else space
    stamp = day.isoformat()
    path = Path(folder.daily_dir) / f"{stamp}.md"
    if sealed(space):
        return path
    members = retrieval.space_projects(engine, space)
    if per_repo:
        members &= {project_id}
    listed = [
        project
        for project in sorted(engine.projects(), key=lambda item: str(item["root"]))
        if project["project_id"] in members
    ]
    # Read-only (never creates or migrates a member store), bounded by `seconds`.
    stores = storage.ReadOnlyStores(
        {project["project_id"]: Path(project["root"]) for project in listed}
    )
    deadline = None if seconds is None else time.monotonic() + seconds
    sessions: list[str] = []
    session_total = 0
    unattributed = 0
    done: list[str] = []
    for project in listed:
        root = Path(project["root"])
        label = redact_secrets(str(project.get("name") or root.name))
        if deadline is not None and time.monotonic() >= deadline:
            sessions.append(f"- {label}: session log not read (time limit)")
            continue
        room = max(MAX_ROWS_PER_DAY - len(sessions), 0)
        try:
            total, rows, unknown = _day_rows(stores, project["project_id"], stamp, space, room)
        except (OSError, ValueError, sqlite3.Error):
            sessions.append(f"- {label}: session log unavailable")
            continue
        unattributed += unknown
        sessions += [_session_line(label, dict(row)) for row in rows]
        session_total += total
        if len(done) <= MAX_DONE_LINES:
            done += _done_lines(root, stamp, label)
    shown = _more(sessions, session_total, MAX_ROWS_PER_DAY, "- ")
    if unattributed:
        shown.append(f"- {unattributed} unattributed turns")
    lines = [
        f"# {stamp} · {space.id}",
        "",
        "Generated from the session log; edits here are overwritten.",
        "",
        "## Sessions",
        *(shown or ["- none"]),
        "",
        "## Done",
        *(_more(done, len(done), MAX_DONE_LINES, "  ") or ["- none recorded"]),
        "",
    ]
    if not continuity.write_safely(path, Path(folder.root), "\n".join(lines), replace=True):
        raise OSError(f"daily note path is unsafe or not writable: {path}")
    return path
