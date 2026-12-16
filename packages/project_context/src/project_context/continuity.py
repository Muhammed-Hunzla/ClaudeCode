"""Per-branch resume note, the Stop record check and the session-start card."""

import contextlib
import fcntl
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import changelog_format, git_tools, session_log, storage, verify_gate
from .fs_safety import file_sha256, inside
from .ingest import clip_text, keyed, redact_secrets, session_key
from .models import CARD_START, RECORD_CONTINUATION, call_optional

HEADINGS = ("Goal", "Done", "In flight", "Next step", "Exact commands", "Open questions")
HEADER_MARK = "<!-- resume note: the project-context hook writes this header; edit the body -->"
_HEADER = re.compile(
    r"^Branch: (?P<branch>.+?) · HEAD: (?P<head>\S+) · Updated: (?P<updated>\S+) · "
    r"Client: (?P<client>\S+) · Session: (?P<session>.+)$"
)
_GIT_TIMEOUT = 3  # these run on the hook path
_MEMORY_IGNORE = ".project-memory/"  # info/exclude line for worktree resume notes
RECORD_CHECK_SKIPPED = "Record check skipped: git did not answer in time."


def _stamp() -> str:
    """UTC time with a fixed width, so two stamps compare correctly as strings."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def note_name(branch: str) -> str:
    """A file-safe name for a branch label (`feat/x` -> `feat-x-<hash>`).

    A name that sanitising (or lowercasing, for case-insensitive filesystems) would change gets a
    short hash of the original, so branches that sanitise alike keep separate notes.
    """
    if not branch:
        return "no-git"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-.")[:120].strip("-.")
    if safe and safe == branch and safe == safe.lower():
        return safe
    digest = hashlib.sha1(branch.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    return f"{safe or 'no-git'}-{digest}"


def resume_path(root: Path, branch: str) -> Path:
    return Path(root) / ".project-memory" / "resume" / f"{note_name(branch)}.md"


def template() -> str:
    return "\n".join(f"## {heading}\n" for heading in HEADINGS)


def _lines(text: str) -> str:
    return text.replace("\r\n", "\n")


def split_note(text: str) -> tuple[dict[str, str] | None, str]:
    """(header fields, body) of a resume note; the header is None until the hook stamps it.

    Tolerates CRLF line ends and a BOM or blank lines before the header mark.
    """
    text = _lines(text)
    probe = text.lstrip("﻿\n ")
    if not probe.startswith(HEADER_MARK):
        return None, text
    lines = probe.split("\n", 2)
    match = _HEADER.match(lines[1]) if len(lines) > 1 else None
    body = lines[2] if len(lines) > 2 else ""
    return (match.groupdict() if match else None), body.lstrip("\n")


def section(text: str, heading: str) -> str:
    """The trimmed text under `## heading`, up to the next `## ` heading outside a code fence."""
    collected: list[str] | None = None
    fence: str | None = None
    for line in _lines(text).split("\n"):
        marker = line.lstrip()[:3]
        if marker in ("```", "~~~") and fence in (None, marker):
            fence = None if fence else marker
        elif fence is None and line.startswith("## "):
            if collected is not None:
                break
            if line[3:].rstrip(" \t") == heading:
                collected = []
            continue
        if collected is not None:
            collected.append(line)
    return "\n".join(collected).strip() if collected is not None else ""


def create_note(path: Path, root: Path) -> bool:
    """Create the template atomically; False when the note exists or the path is unsafe.

    The template is written to a temp file in the same folder and hard-linked to the path, so a
    reader never sees a half-written note. `os.link` fails when the path exists (another session
    created it first, which is fine), never overwrites a note already filled in, and refuses a
    symlink (even a dangling one) there. A path resolving outside root is never written.
    """
    return write_safely(path, root, template(), replace=False)


def write_safely(path: Path, root: Path, text: str, replace: bool) -> bool:
    """Write text to path through a temp file in the same folder; False when unsafe or failed.

    Nothing outside root is written and a symlink at path is never followed. replace=True swaps
    the file in with `os.replace` (a reader sees the old or the new text, never half); replace=False
    hard-links it, which fails when the path exists, so an existing file is never overwritten.
    """
    if path.is_symlink() or not inside(path, root):
        return False
    temp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not inside(path.parent, root):
            return False
        with open(temp, "x", encoding="utf-8") as handle:
            handle.write(text)
        if replace:
            if path.is_file():
                shutil.copymode(path, temp)  # keep the note's permissions across the swap
            os.replace(temp, path)
        else:
            os.link(temp, path)
    except (OSError, UnicodeError):  # OSError includes FileExistsError
        return False
    finally:
        temp.unlink(missing_ok=True)
    return True


def _hash(path: Path) -> str | None:
    try:
        return file_sha256(path)
    except OSError:
        return None


def _key(client: str, session: str) -> str:
    # A secret-bearing session id never reaches sync_state (same keying as verify_gate).
    return session_key("continuity", client, session)


def _started_key(client: str, session: str) -> str:
    return session_key("continuity-started", client, session)


def turn_state(engine: Any, project: str, client: str, session: str) -> dict[str, Any] | None:
    """This turn's resume-note snapshot; None means no snapshot (before the first prompt, after
    clear_turn, or when begin_turn skipped it after a failure).

    In a snapshot, `path` is None while `root` is set when the note path was unsafe (it resolved
    outside the project root), so no note is read or written.
    """
    with engine.connect(project) as db:
        state = storage.load_state(db, _key(client, session), tolerant=True)
    return state if isinstance(state, dict) else None


def _save(
    engine: Any, project: str, client: str, session: str, state: dict[str, Any] | None
) -> None:
    with engine.connect(project) as db:
        storage.save_state(db, _key(client, session), state, "continuity")


def clear_turn(engine: Any, project: str, client: str, session: str) -> None:
    _save(engine, project, client, session, None)


def begin_turn(engine: Any, project: str, client: str, session: str, cwd: str | None) -> None:
    """Snapshot the branch's resume note at prompt time; create the template when missing.

    Notes belong to the project root. The branch comes from the session's checkout only when that
    is the project's own repository (or a linked worktree of it); a cwd in an unrelated
    repository falls back to the project root's own branch, so it cannot select or create this
    project's notes. Runs on the prompt hook path, so a failure here skips the snapshot rather
    than failing the prompt.
    """
    try:
        _begin_turn(engine, project, client, session, cwd)
    except Exception as error:  # noqa: BLE001 - never crash the prompt hook
        # One line, type and message only: no note contents.
        print(
            f"project-context: continuity snapshot skipped: {type(error).__name__}: {error}",
            file=sys.stderr,
        )


def _begin_turn(engine: Any, project: str, client: str, session: str, cwd: str | None) -> None:
    project_root = Path(engine.project_root(project)).resolve()
    here = git_tools.toplevel(cwd, timeout=_GIT_TIMEOUT) if cwd else None
    checkout = git_tools.checkout_dir(project_root, here, timeout=_GIT_TIMEOUT) if here else None
    root = git_tools.toplevel(checkout or project_root, timeout=_GIT_TIMEOUT)
    branch = (
        git_tools.branch_label(root, timeout=_GIT_TIMEOUT, known_repo=True) if root else "no-git"
    )
    main_note = resume_path(project_root, branch)
    # A linked worktree keeps its own copy (a worktree session may not write the main checkout);
    # save_note copies it back to the main note, which is the one other sessions read.
    linked = checkout is not None and root is not None and checkout != project_root
    note_root = checkout if linked and checkout is not None else project_root
    note = resume_path(note_root, branch)
    safe = inside(note, note_root)
    if linked and root is not None:
        _exclude_memory(root)
        if safe and not note.exists() and inside(main_note, project_root):
            seed = None if main_note.is_symlink() else _read(main_note)
            if seed is not None:
                write_safely(note, note_root, seed, replace=False)
    if root is not None:
        create_note(note, note_root)
    with engine.connect(project) as db:
        started = storage.load_state(db, _started_key(client, session), tolerant=True) or {}
        started_at = started.get("started") or _stamp()
        storage.save_state(db, _started_key(client, session), {"started": started_at}, "continuity")
    _save(
        engine,
        project,
        client,
        session,
        {
            "root": str(root) if root else None,
            "branch": branch,
            "path": str(note) if safe else None,
            "note_root": str(note_root),
            "main_path": str(main_note) if linked and inside(main_note, project_root) else None,
            "note_hash": _hash(note) if safe else None,
            "started": started_at,
            "blocks": 0,
            "updated": False,
        },
    )


HISTORY_KEEP = 5
_LOCK_WAIT = 2.0  # seconds to wait for another session's save before giving up


def _exclude_memory(top: Path) -> None:
    """Keep worktree memory folders out of git through the repository's shared info/exclude
    (never a tracked file: a branch's .gitignore may not name the folder)."""
    common = git_tools.common_dir(top, timeout=_GIT_TIMEOUT)
    if common is None:
        return
    exclude = common / "info" / "exclude"
    if exclude.is_symlink():
        return
    existing = _read(exclude) if exclude.exists() else ""
    if existing is None or _MEMORY_IGNORE in existing.splitlines():
        return
    with contextlib.suppress(OSError):
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a", encoding="utf-8") as handle:
            handle.write(("\n" if existing and not existing.endswith("\n") else "") + _MEMORY_IGNORE + "\n")


def _copy_back(state: dict[str, Any], text: str, main_root: Path) -> str | None:
    """Copy a saved worktree note to the main checkout's note; a notice when it could not."""
    if not state.get("main_path"):
        return None
    main = Path(state["main_path"])
    if inside(main.parent, main_root) and not main.parent.is_symlink():
        with contextlib.suppress(OSError):
            main.parent.mkdir(parents=True, exist_ok=True)  # the lock file lives there
    with _locked(main, main_root) as held:
        if held and write_safely(main, main_root, text, replace=True):
            return None
    return f"Resume note saved in the worktree but not copied to {main}; it will retry."


def _tag(session: str) -> str:
    """A short file-name part for an (already keyed) session id; long ids keep a distinct hash."""
    name = note_name(session)
    return name if len(name) <= 24 else hashlib.sha1(session.encode()).hexdigest()[:12]


def _history(path: Path) -> Path:
    return path.parent / ".history" / path.stem


def _sequence(version: Path) -> int:
    number = version.name.split("-", 1)[0].rsplit(".", 1)[-1]
    return int(number) if number.isdigit() else 0


def _versions(path: Path) -> list[Path]:
    folder = _history(path)
    return sorted(folder.glob("*.md"), key=_sequence) if folder.is_dir() else []


def _asides(path: Path) -> list[Path]:
    found = path.parent.glob(f"{path.stem}.conflict-*.md")
    return sorted((a for a in found if a.is_file() and not a.is_symlink()), key=_aside_sequence)


def _aside_sequence(aside: Path) -> int:
    number = aside.stem.rsplit("-", 1)[-1]
    return int(number) if number.isdigit() else 0


def _next_number(last: int) -> int:
    """A strictly increasing number: the clock, or one past the last used when time stands still."""
    return max(time.time_ns(), last + 1)


def _keep_version(path: Path, text: str, session: str, root: Path) -> None:
    """Add text as the newest version and keep only the last HISTORY_KEEP versions.

    Best effort: nothing here raises, so a history problem never blocks saving the note.
    """
    try:
        versions = _versions(path)
        number = _next_number(_sequence(versions[-1]) if versions else 0)
        name = f"{number:020d}-{_tag(session)}.md"
        if not write_safely(_history(path) / name, root, text, replace=True):
            return
        for old in _versions(path)[:-HISTORY_KEEP]:
            old.unlink(missing_ok=True)
    except (OSError, ValueError):
        return


def _header(branch: str, head: str | None, client: str, session: str) -> str:
    return (
        f"{HEADER_MARK}\nBranch: {branch} · HEAD: {head or '-'} · Updated: {_stamp()} · "
        f"Client: {client} · Session: {session}\n\n"
    )


def _mirror(
    engine: Any, project: str, session: str, branch: str, path: Path, text: str, source_id: str
) -> str | None:
    """Record text as a `resume-note` event; ingest redacts or quarantines secrets.

    A mirror failure is a notice, never an error: the files stay the source of the note.
    """
    try:
        engine.record_event(
            project,
            {
                "source": "resume-note",
                "session_id": session,
                "source_id": source_id,
                "role": "assistant",
                "body": text,
                "branch": branch,
                "metadata": {"kind": "resume_note", "path": f".project-memory/resume/{path.name}"},
            },
        )
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return "Resume note saved but not mirrored into the project store."
    return None


@contextmanager
def _locked(path: Path, root: Path) -> Iterator[bool]:
    """Hold an exclusive lock on the resume folder's lock file; yields False when not obtained.

    Waits up to _LOCK_WAIT seconds. A symlinked or out-of-root lock file is refused. The lock is
    an advisory `flock` on this machine's filesystem; it does not coordinate separate hosts.
    """
    lock = path.parent / ".lock"
    descriptor: int | None = None
    try:
        if not lock.is_symlink() and inside(path.parent, root):
            descriptor = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            deadline = time.monotonic() + _LOCK_WAIT
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        os.close(descriptor)
                        descriptor = None
                        break
                    time.sleep(0.05)
    except OSError:
        if descriptor is not None:
            os.close(descriptor)
        descriptor = None
    try:
        yield descriptor is not None
    finally:
        if descriptor is not None:
            os.close(descriptor)  # closing releases the lock


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def _set_aside(
    engine: Any,
    project: str,
    session: str,
    state: dict[str, Any],
    path: Path,
    root: Path,
    body: str,
    restore: str | None,
    owner: str,
) -> tuple[bool, str | None]:
    """Keep this save's note text beside the note, mirror it, and restore the owner's text."""
    last = max((_aside_sequence(a) for a in _asides(path)), default=0)
    number = _next_number(last)
    aside = path.with_name(f"{path.stem}.conflict-{_tag(session)}-{number:020d}.md")
    if not write_safely(aside, root, body, replace=False):
        return False, (
            f"Resume note kept as it is: a newer session ({owner}) updated it, and this "
            f"session's text could not be set aside in {aside.name}."
        )
    mirror = _mirror(
        engine, project, session, state["branch"], aside, body,
        f"resume-conflict:{note_name(state['branch'])}:{number}",
    )  # fmt: skip
    notice = (
        f"Resume note kept: a newer session ({owner}) updated it after this session started. "
        f"The note's text at save time is in {aside}; merge it by hand."
    )
    if restore is not None and not write_safely(path, root, restore, replace=True):
        state["note_hash"] = _hash(path)  # the text is set aside; do not set it aside again
        return False, notice + " The note itself could not be restored."
    state["note_hash"] = _hash(path)
    return restore is not None, notice + (f" {mirror}" if mirror else "")


def save_note(
    engine: Any, project: str, client: str, session: str, state: dict[str, Any] | None
) -> tuple[bool, str | None]:
    """Stamp the header on a note changed this turn, keep its history and mirror it.

    Returns (updated, notice). (False, None) means no snapshot, an unsafe path, or an unchanged
    note; the three cases are indistinguishable. The newest of the note's own header and its latest history
    version names the owner. A note whose owner is another session that saved after this
    session started is kept as it is, and the note's text at save time is set aside (and
    mirrored) for a manual merge. The rule cannot tell who typed an unsaved mid-turn edit, so
    that text may belong to the other session; nothing is lost either way. A session that
    started before another session's save stays "older" for the rest of its life. Ordering uses the
    wall clocks of the sessions' machines, so large clock skew can misjudge which is newer.
    Saving is serialized by a lock; if it cannot be taken the note is left unsaved this turn.
    The mirror and history are best effort; their failure never undoes the saved note.
    """
    if not state or not state.get("path"):  # no snapshot, or the note path was unsafe
        return False, None
    path = Path(state["path"])
    if path.is_symlink() or _hash(path) == state.get("note_hash"):
        return False, None
    try:
        project_root = Path(engine.project_root(project)).resolve()
    except (OSError, ValueError):
        return False, None
    note_root = Path(state["note_root"]) if state.get("note_root") else project_root
    with _locked(path, note_root) as held:
        if not held:
            return False, "Resume note not saved: another session is saving it; it will retry."
        updated, notice = _save_locked(engine, project, client, session, state, path, note_root)
    if updated:  # a worktree note also goes to the main checkout's note (outside the lock)
        copied = _copy_back(state, _read(path) or "", project_root)
        notice = " ".join(part for part in (notice, copied) if part) or None
    return updated, notice


def _save_locked(
    engine: Any,
    project: str,
    client: str,
    session: str,
    state: dict[str, Any],
    path: Path,
    project_root: Path,
) -> tuple[bool, str | None]:
    text = _read(path)
    if text is None or _hash(path) == state.get("note_hash"):
        return False, None
    session = keyed(session)  # a secret-bearing id never reaches the header or a file name
    live_header, body = split_note(text)
    versions = _versions(path)
    latest = _read(versions[-1]) if versions else None
    history_header, latest_body = split_note(latest) if latest is not None else (None, None)
    if latest_body is not None and latest_body.strip() == body.strip():
        state["note_hash"] = _hash(path)
        return False, None
    known = [h for h in (live_header, history_header) if h]
    owner = max(known, key=lambda h: h["updated"], default=None)
    if owner and owner["session"] != session and owner["updated"] > state["started"]:
        # By value, not identity: the live and history headers are normally the same text.
        same = (
            history_header is not None
            and history_header["session"] == owner["session"]
            and history_header["updated"] == owner["updated"]
        )
        restore = latest if same else None
        return _set_aside(
            engine, project, session, state, path, project_root, body, restore, owner["session"]
        )
    root = Path(state["root"]) if state.get("root") else None
    head = git_tools.head_sha(root, short=True, timeout=_GIT_TIMEOUT) if root else None
    stamped = _header(state["branch"], head, client, session) + body.strip() + "\n"
    # Note first, history second (both under the lock): a failed note write leaves no phantom
    # version, and a failed history write never undoes the saved note.
    if not write_safely(path, project_root, stamped, replace=True):
        return False, "Resume note could not be saved (the write failed); it will retry."
    _keep_version(path, stamped, session, project_root)
    state["note_hash"] = _hash(path)
    return True, _mirror(
        engine,
        project,
        session,
        state["branch"],
        path,
        stamped,
        f"resume:{note_name(state['branch'])}",
    )


_CHANGELOG_PROBLEMS_SHOWN = 3


def _changelog_issue(root: Path, snapshot: dict[str, Any]) -> str | None:
    """Why CHANGELOG.md does not yet record this turn; None when it does or does not exist.

    The entry format itself is judged only by changelog_format.problems (one rule, P1).
    """
    path = root / "CHANGELOG.md"
    if not path.is_file():
        return None
    text = _read(path)
    if text is None:
        return None
    base_text = _base_changelog(root, path, snapshot)
    if base_text is None:
        return "no new entry this turn"  # untracked before the turn and not touched since
    gained = Counter(changelog_format.unreleased_entries(text)) - Counter(
        changelog_format.unreleased_entries(base_text)
    )
    if not gained:
        return "no new entry this turn"
    found = changelog_format.problems(text)
    if not found:
        return None
    # `problems` judges the whole file; it cannot say which lines predate this turn.
    return "; ".join(found[:_CHANGELOG_PROBLEMS_SHOWN]) + " (fix any older malformed lines too)"


def _base_changelog(root: Path, path: Path, snapshot: dict[str, Any]) -> str | None:
    """CHANGELOG.md as it was when the turn began; "" when it did not exist then.

    None means the file was untracked before the turn and its mtime has not changed since.
    An untracked file that did change this turn is compared against "": the turn's earlier
    contents are not recorded (only its mtime), so any Unreleased entry in it counts as new.
    A reworded Unreleased entry also counts as new (accepted).
    """
    try:
        shown = git_tools.run(
            root, "show", f"{snapshot['base']}:CHANGELOG.md", timeout=_GIT_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        return ""
    if shown.returncode == 0:
        return shown.stdout
    before = snapshot.get("untracked", {}).get("CHANGELOG.md")
    try:
        unchanged = before is not None and path.stat().st_mtime_ns == before
    except OSError:
        return ""
    return None if unchanged else ""


def _missing(
    engine: Any,
    project: str,
    client: str,
    session: str,
    state: dict[str, Any],
    changed: list[str] | None = None,
) -> list[tuple[str, str]]:
    """(instruction, short label) for each record this turn still owes.

    No resume note is required when its path was unsafe (state["path"] is None): it cannot be
    written. The reason never lists file names, only the note path and fixed headings.
    """
    snapshot = verify_gate.turn_snapshot(engine, project, client, session)
    if not state.get("root") or not snapshot:
        return []
    root = Path(snapshot["root"])
    if changed is None:
        changed = verify_gate.changed_paths(root, snapshot, timeout=_GIT_TIMEOUT)
    if not [path for path in changed if not verify_gate.is_doc(path)]:
        return []
    missing = []
    if state.get("path") and not state["updated"]:
        note = f"update the resume note {state['path']} under the headings "
        note += f"{', '.join(HEADINGS)} (the hook writes the header)"
        missing.append((note, "a resume-note update"))
    issue = _changelog_issue(root, snapshot) if snapshot.get("verified_state") else None
    if issue:
        line = "add one line to CHANGELOG.md in the form `- [Area] what changed` "
        line += f"(verification passed; {issue})"
        missing.append((line, "a CHANGELOG `- [Area]` line"))
    return missing


def check_stop(
    engine: Any,
    project: str,
    client: str,
    session: str,
    payload: dict[str, Any],
    changed: list[str] | None = None,
) -> dict[str, Any]:
    """Block once when source changed this turn but its records (resume note, changelog
    line) did not; the second Stop in the same turn passes with a visible warning.

    save_note runs first, so a note written this turn counts (and its hash is refreshed).
    `changed` is this Stop's verify_gate.changed_paths when the caller already has it.
    """
    state = turn_state(engine, project, client, session)
    if not state:
        return {}
    updated, notice = save_note(engine, project, client, session, state)
    state["updated"] = bool(state.get("updated") or updated)
    messages = [notice] if notice else []
    try:
        missing = _missing(engine, project, client, session, state, changed)
    except (OSError, subprocess.SubprocessError):
        # Unknown changes owe nothing this Stop (fail open), but visibly; no paths or errors.
        missing = []
        messages.append(RECORD_CHECK_SKIPPED)
    verdict: dict[str, Any] = {}
    if missing and not state.get("blocks"):
        state["blocks"] = 1
        verdict = {
            "decision": "block",
            "reason": RECORD_CONTINUATION
            + "Record check: source files changed this turn. Before finishing, "
            + "; and ".join(text for text, _ in missing)
            + ". Then finish again.",
        }
    elif missing:
        messages.append(
            "Record check: finished without "
            + " and ".join(label for _, label in missing)
            + "; the next session will not see this work."
        )
    _save(engine, project, client, session, state)
    if messages:
        verdict["systemMessage"] = " ".join(messages)
    return verdict


CARD_LIMIT = 2000
_NOTE_CLIP = 900
_ITEM_CLIP = 300
_PROFILE_TITLE = "Profile (confirmed):"  # knowledge.profile_text's first line; the card has its own


def _fit(lines: list[str], limit: int = CARD_LIMIT) -> str:
    """Join lines in priority order; the first line that does not fit is clipped, the rest drop."""
    text = ""
    for line in lines:
        candidate = f"{text}\n{line}" if text else line
        if len(candidate) > limit:
            room = limit - len(text) - (1 if text else 0)
            if room > 1:
                text = (f"{text}\n" if text else "") + clip_text(line, room)
            break
        text = candidate
    return text


def _card_note(path: Path, root: Path) -> str:
    """The resume note's text, read within the shared size cap and redacted as a whole.

    Redacting before anything is split or clipped keeps a multi-line secret from leaking its
    body lines. "" for a missing, unreadable, symlinked or out-of-root note.
    """
    try:
        if path.is_symlink() or not inside(path, root):
            return ""
        return redact_secrets(session_log.read_note(path))
    except (OSError, ValueError):
        return ""


def _uncommitted(top: Path) -> int | None:
    """Changed files outside the memory folder; None when git did not answer."""
    try:
        status = git_tools.run(top, "status", "--porcelain", timeout=_GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    if status.returncode != 0:
        return None
    return sum(1 for line in status.stdout.splitlines() if ".project-memory" not in line)


def _count(value: int | None) -> str:
    return "unknown" if value is None else str(value)


def _since_last_turn(engine: Any, project: str, client: str, session: str, top: Path) -> str:
    last = session_log.last_turn(engine, project, client, session)
    commits = session_log.new_commits(top, last["head"]) if last else []
    return (
        f"Since your last turn: {len(commits)} new commit(s), "
        f"{_count(_uncommitted(top))} uncommitted change(s)."
    )


def own_profile_allowed(engine: Any, project: str, client: str, session: str) -> bool:
    """Whether this session may see (card) or write (SessionStart) this project's profile; the
    walls hold both ways.

    No pin: the project's own space decides inside knowledge.profile_text. A pin must be valid
    (not an `invalid:*` sealed space) and be the project's own space; any failure says no.
    """
    try:
        pin = session_log.pinned(engine, project, client, session)
        if pin is None:
            return True
        if session_log.sealed(pin):
            return False
        from . import spaces

        own = spaces.space_for_path(engine.project_root(project))
        return str(own.id) == str(pin.id)
    except Exception:  # noqa: BLE001 - unknown pin or space: show no profile
        return False


def _profile_line(lines: list[str], engine: Any, project: str, client: str, session: str) -> None:
    if not own_profile_allowed(engine, project, client, session):
        return
    profile = call_optional(lines, "Profile", "knowledge", "profile_text", engine, project)
    if profile:
        text = " ".join(redact_secrets(str(profile)).split()).removeprefix(_PROFILE_TITLE).strip()
        if text:
            lines.append("Profile: " + clip_text(text, _ITEM_CLIP))


def session_card(engine: Any, project: str, client: str, session: str, source: str) -> str:
    """The SessionStart card (at most CARD_LIMIT characters), shaped by the start source.

    Never raises: it runs on the SessionStart hook path.
    """
    try:
        return _fit(_card_lines(engine, project, client, session, source))
    except Exception as exc:  # noqa: BLE001 - a card problem must not fail the session start
        return f"{_card_title(source)} unavailable ({type(exc).__name__})"


def _card_title(source: str) -> str:
    """`SESSION CARD (<source>)`, from the shared injected-context start (models.CARD_START)."""
    return f"{CARD_START}{source})"


def _card_lines(engine: Any, project: str, client: str, session: str, source: str) -> list[str]:
    space = session_log.space_id(engine, project, client, session)
    if space.startswith("invalid:"):
        # Sealed: fixed text, decided before any git or project lookup. The space id of a walled
        # folder holds its path, and the branch and project path are not for this session.
        return [
            f"{_card_title(source)} · sealed",
            "Space sealed: no project context is shown to this session.",
        ]
    root = Path(engine.project_root(project))
    top = git_tools.toplevel(root, timeout=_GIT_TIMEOUT)
    raw_branch = git_tools.branch_label(top, timeout=_GIT_TIMEOUT, known_repo=top is not None)
    # The note lives where begin_turn put it (the raw branch); only the shown text is redacted.
    path = resume_path(root, raw_branch)
    branch, shown = redact_secrets(raw_branch), redact_secrets(str(path))
    lines = [f"{_card_title(source)} · space {redact_secrets(space)} · branch {branch}"]
    with contextlib.suppress(Exception):  # an unreadable pin already shows as space unknown
        pin = session_log.pinned(engine, project, client, session)
        from . import spaces

        cabinet = spaces.cabinet_notice(pin, client)
        if cabinet:
            lines.append("Note: " + cabinet + ".")
    header, body = split_note(_card_note(path, root))
    note = "" if body.strip() == template().strip() else body.strip()
    if call_optional(lines, "Context switch", "retrieval", "context_paused", root):
        lines.append("Lookups paused: per-prompt context is switched off.")
    missing = f"No resume note yet: {shown}"
    if source == "resume":
        lines.append("Next step: " + (section(note, "Next step") or "(none recorded)"))
        if top is not None:
            lines.append(_since_last_turn(engine, project, client, session, top))
    elif source in {"clear", "compact", "fork"}:
        writer = f" (written by session {keyed(header['session'])})" if header else ""
        if len(note) > _NOTE_CLIP:  # a long note must not push these out of the card
            for heading in ("Next step", "Exact commands"):
                if section(note, heading):
                    lines.append(f"{heading}: {clip_text(section(note, heading), _ITEM_CLIP)}")
        lines.append(f"Resume note {shown}{writer}:\n{note}" if note else missing)
    else:
        lines.append(f"Resume note {shown}:\n{clip_text(note, _NOTE_CLIP)}" if note else missing)
        if top is not None:
            lines.append(f"Uncommitted changes: {_count(_uncommitted(top))}")
        questions = section(note, "Open questions")
        if questions:
            lines.append("Open questions: " + clip_text(questions, _ITEM_CLIP))
        failures = call_optional(lines, "Health status", "health", "failures_for_card")
        if failures:
            joined = "; ".join(str(item) for item in failures)
            lines.append("Health problems: " + redact_secrets(joined))
        pointer = call_optional(lines, "Code graph", "retrieval", "code_graph_pointer", root)
        if pointer:
            lines.append(redact_secrets(str(pointer)))
    # Every start source: the code map stays in auto mode (build, enable, refresh or git init).
    auto = call_optional(lines, "Code map", "code_graph", "auto_mode", root, client)
    if auto:
        lines.append(str(auto))
    _profile_line(lines, engine, project, client, session)
    return lines
