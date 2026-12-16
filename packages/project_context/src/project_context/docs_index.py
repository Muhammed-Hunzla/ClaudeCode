"""Repository docs as heading-level pointers, plus the shared file-backed pointer index.

The index (pointer_files/pointer_chunks/pointer_fts) is derived and rebuildable. A file is
re-chunked when its mtime or size changes or when it has no pointer_files row (forget empties
the whole index). code_graph.py reuses the same index.
"""

import hashlib
import heapq
import os
import re
import sqlite3
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .fs_safety import inside, is_secret_path
from .ingest import marker_safe_cut, redact
from .retrieval import (
    BODY_WEIGHT,
    LOCATOR_BYTES,
    TITLE_WEIGHT,
    Pointer,
    clip,
    coverage,
    fts_expression,
    query_terms,
)

SOURCE = "doc"
DOC_FILES = (
    "README.md",
    "AGENTS.md",
    "ROADMAP.md",
    "KNOWN_ISSUES.md",
    "docs/ROADMAP.md",
    "docs/KNOWN_ISSUES.md",
    "docs/PROJECT_CONTEXT.md",
    "docs/DECISIONS.md",
)
ADR_GLOBS = ("docs/decisions/*.md", "docs/adr/*.md", "docs/adrs/*.md")
CODEX_AUTOLOADED = ("AGENTS.md",)
CLAUDE_AUTOLOADED = ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")
# Whether Claude Code loads a root AGENTS.md as project instructions is not guaranteed across
# client versions. False is the safe default: at worst a few pointers duplicate loaded text.
# @imports from CLAUDE.md files are followed either way.
CLAUDE_LOADS_AGENTS_MD = False
MAX_FILE_BYTES = 512 * 1024
MAX_DOC_FILES = 200
REFRESH_SECONDS = 2.0  # wall-clock budget for one refresh; the next one continues
CHUNK_BODY_CHARS = 4000
_HEADING = re.compile(r"^(#{1,3})\s+(.+?)(?:\s+#+)?\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_IMPORT = re.compile(r"(?<![\w`])@([~\w./-]+\.md)\b")


@dataclass(frozen=True)
class Chunk:
    kind: str
    title: str
    level: str
    locator: str
    body: str


Builder = Callable[[str, Path], list[Chunk]]


def _vetted(
    path: Path, resolved_root: Path, suffix: str = ".md", max_bytes: int | None = None
) -> Path | None:
    """The resolved path when it is a `suffix` file inside the root, not a secret, within the cap.

    Every check is applied to the resolved path, so a symlink cannot smuggle in a secret file
    (`README.md -> .env`) or a file outside the project.
    """
    limit = MAX_FILE_BYTES if max_bytes is None else max_bytes
    try:
        resolved = path.resolve()
        if resolved.suffix.lower() != suffix or is_secret_path(resolved, resolved_root):
            return None
        if not inside(resolved, resolved_root) or not resolved.is_file():
            return None
        info = resolved.stat()
        # A hard link cannot be told from a secret file by name, so any shared inode is skipped.
        return resolved if info.st_size <= limit and info.st_nlink <= 1 else None
    except (OSError, RuntimeError, ValueError):
        return None


def read_vetted(
    path: Path,
    root: Path,
    suffix: str = ".md",
    max_bytes: int | None = None,
    prefix: int | None = None,
) -> str:
    """Read a vetted file; the open handle is checked against the path so a swap cannot slip in.

    Raises OSError for a file that is not a plain in-project `suffix` file within `max_bytes`.
    With `prefix`, only the first `prefix` bytes are read (the file is still fully vetted).
    """
    resolved_root = root.resolve()
    resolved = _vetted(path, resolved_root, suffix, max_bytes)
    if resolved is None:
        raise OSError("not a readable project document")
    descriptor = os.open(resolved, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as handle:
        opened = os.fstat(handle.fileno())
        current = os.stat(resolved)
        if (
            not stat.S_ISREG(opened.st_mode)
            or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
            or _vetted(resolved, resolved_root, suffix, max_bytes) != resolved
        ):
            raise OSError("document changed while it was being opened")
        limit = prefix if prefix is not None else MAX_FILE_BYTES if max_bytes is None else max_bytes
        return handle.read(limit).decode("utf-8", errors="replace")


def _read_text(path: Path, root: Path) -> str:
    return read_vetted(path, root)


def _relative(root: Path, path: Path) -> str | None:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, RuntimeError, ValueError):
        return None


def claude_loaded(root: Path) -> set[str]:
    """Repo files Claude Code auto-loads: memory files, their @imports and (optionally) AGENTS.md.

    Every file passes the same gate as an indexed document before it is read, and an @import
    that is outside the project, a secret or inside a fenced block is ignored.
    """
    loaded: set[str] = set()
    resolved_root = root.resolve()
    pending = [root / name for name in CLAUDE_AUTOLOADED]
    if CLAUDE_LOADS_AGENTS_MD:
        pending.append(root / "AGENTS.md")
    seen: set[Path] = set()
    while pending:
        path = pending.pop()
        resolved = _vetted(path, resolved_root)
        if resolved is None or resolved in seen:
            continue
        seen.add(resolved)
        relative = _relative(resolved_root, resolved)
        if relative is None:
            continue
        loaded.add(relative)
        try:
            text = _read_text(resolved, root)
        except OSError:
            continue
        for match in _IMPORT.finditer(_unfenced(text)):
            target = Path(match.group(1)).expanduser()
            pending.append(target if target.is_absolute() else resolved.parent / target)
    return loaded


def _unfenced(text: str) -> str:
    kept: list[str] = []
    fenced = False
    for line in text.replace("\r\n", "\n").split("\n"):
        if _FENCE.match(line):
            fenced = not fenced
        elif not fenced:
            kept.append(line)
    return "\n".join(kept)


def auto_loaded_by_both(root: Path) -> set[str]:
    codex: set[str] = set()
    for name in CODEX_AUTOLOADED:
        relative = _relative(root, root / name) if (root / name).is_file() else None
        if relative:
            codex.add(relative)
    return codex & claude_loaded(root)


def candidate_files(root: Path) -> dict[str, Path]:
    """Vetted project docs, at most MAX_DOC_FILES; pointer paths stay relative to `root`."""
    paths = [root / name for name in DOC_FILES]
    try:
        for pattern in ADR_GLOBS:
            # Newest first (ADR numbers ascend), so the cap drops the oldest decisions.
            paths.extend(sorted(root.glob(pattern), reverse=True))
    except (OSError, ValueError):
        pass
    found: dict[str, Path] = {}
    resolved_root = root.resolve()
    for path in paths:
        if len(found) >= MAX_DOC_FILES:
            break
        if _vetted(path, resolved_root) is not None:
            found[path.relative_to(root).as_posix()] = path
    if "AGENTS.md" in found:
        for relative in auto_loaded_by_both(root):
            found.pop(relative, None)
    return found


def doc_locator(relative: str, heading: str, start: int, end: int) -> str:
    suffix = f" L{start}-L{end}"
    room = LOCATOR_BYTES - len(relative.encode()) - 1 - len(suffix.encode())
    return f"{relative}#{clip(heading, max(room, 8))}{suffix}"


def chunk_markdown(relative: str, text: str) -> list[Chunk]:
    """Chunks by H2/H3; each title and body is prefixed with its heading path."""
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    stem = Path(relative).stem
    document = stem
    h2: str | None = None
    marks: list[tuple[int, list[str]]] = [(0, [])]
    fenced = False
    for index, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        match = None if fenced else _HEADING.match(line)
        if not match:
            continue
        depth, name = len(match.group(1)), match.group(2).strip()
        if depth == 1:
            if h2 is None and document == stem:
                document = name
            continue
        if depth == 2:
            h2 = name
            marks.append((index, [name]))
        else:
            marks.append((index, [h2, name] if h2 else [name]))
    chunks: list[Chunk] = []
    for position, (start, headings) in enumerate(marks):
        end = marks[position + 1][0] if position + 1 < len(marks) else len(lines)
        section = lines[start:end]
        if not any(line.strip() and not _HEADING.match(line) for line in section):
            continue
        heading_path = " › ".join([document, *headings])
        leaf = headings[-1] if headings else document
        # Redact the whole body before slicing so a cap can never leave a partial secret.
        body = redact(heading_path + "\n" + "\n".join(section).strip())
        body = (
            body[: marker_safe_cut(body, CHUNK_BODY_CHARS)]
            if len(body) > CHUNK_BODY_CHARS
            else body
        )
        chunks.append(
            Chunk(
                kind="doc",
                title=heading_path,
                level="doc",
                locator=doc_locator(relative, leaf, start + 1, max(start + 1, end)),
                body=body,
            )
        )
    return chunks


def _drop(db: sqlite3.Connection, source: str, relative: str) -> None:
    ids = [
        row[0]
        for row in db.execute(
            "SELECT chunk_id FROM pointer_chunks WHERE source=? AND path=?", (source, relative)
        )
    ]
    for chunk_id in ids:
        db.execute("DELETE FROM pointer_fts WHERE chunk_id=?", (chunk_id,))
    db.execute("DELETE FROM pointer_chunks WHERE source=? AND path=?", (source, relative))


def sync_source(
    db: sqlite3.Connection,
    source: str,
    files: dict[str, Path],
    build: Builder,
    deadline: float | None = None,
) -> int:
    """Re-chunk files that changed or have no index row, drop vanished ones; returns files touched.

    A file with no pointer_files row is always re-chunked, so an index emptied by forget
    refills on the next sync. A file that cannot be read or built is skipped and retried later.
    Past `deadline` (time.monotonic) it stops and keeps what is done; the next sync continues.
    """
    known = {
        row["path"]: (row["mtime_ns"], row["size"])
        for row in db.execute(
            "SELECT path,mtime_ns,size FROM pointer_files WHERE source=?", (source,)
        )
    }
    changed = 0
    for relative in sorted(set(known) - set(files)):
        _drop(db, source, relative)
        db.execute("DELETE FROM pointer_files WHERE source=? AND path=?", (source, relative))
        changed += 1
    for relative, path in sorted(files.items()):
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            info = path.stat()
            if known.get(relative) == (info.st_mtime_ns, info.st_size):
                continue
            chunks = build(relative, path)
        except (OSError, ValueError):
            continue
        _drop(db, source, relative)
        seen: set[str] = set()
        for chunk in chunks:
            chunk_id = hashlib.sha256(
                f"{source}\0{relative}\0{chunk.locator}".encode()
            ).hexdigest()[:24]
            if chunk_id in seen:
                continue
            seen.add(chunk_id)
            title = redact(chunk.title)
            db.execute(
                "INSERT INTO pointer_chunks VALUES(?,?,?,?,?,?,?)",
                (
                    chunk_id,
                    source,
                    relative,
                    chunk.kind,
                    title,
                    chunk.level,
                    redact(chunk.locator),
                ),
            )
            db.execute(
                "INSERT INTO pointer_fts(chunk_id,title,body) VALUES(?,?,?)",
                (chunk_id, title, redact(chunk.body)),
            )
        db.execute(
            "INSERT OR REPLACE INTO pointer_files VALUES(?,?,?,?)",
            (source, relative, info.st_mtime_ns, info.st_size),
        )
        changed += 1
    return changed


def search_source(
    db: sqlite3.Connection, source: str, terms: list[str], limit: int
) -> list[tuple[Pointer, float]]:
    """bm25 (title 4.0 / body 1.0) ranked pointers with their query-term coverage."""
    if not terms or limit <= 0:
        return []
    rows: list[Any] = db.execute(
        "SELECT c.kind,c.title,c.level,c.locator,f.body,"
        f"bm25(pointer_fts,0.0,{TITLE_WEIGHT},{BODY_WEIGHT}) AS score "
        "FROM pointer_fts f JOIN pointer_chunks c ON c.chunk_id=f.chunk_id "
        "WHERE pointer_fts MATCH ? AND c.source=? ORDER BY score LIMIT ?",
        (fts_expression(terms), source, limit),
    ).fetchall()
    return [
        (
            Pointer(row["kind"], row["title"], row["level"], row["locator"]),
            coverage(terms, row["body"]),
        )
        for row in rows
    ]


def refresh_deadline() -> float:
    """One REFRESH_SECONDS budget (time.monotonic); refresh_indexes shares it per prompt."""
    return time.monotonic() + REFRESH_SECONDS


def refresh(engine: Any, project: str, deadline: float | None = None) -> int:
    """Bring the docs index up to date; bounded by MAX_DOC_FILES, MAX_FILE_BYTES and
    `deadline` (default: its own refresh_deadline()), and never raises."""
    deadline = refresh_deadline() if deadline is None else deadline
    try:
        root = engine.project_root(project)

        def build(relative: str, path: Path) -> list[Chunk]:
            return chunk_markdown(relative, _read_text(path, root))

        files = candidate_files(root)
        with engine.connect(project) as db:
            return sync_source(db, SOURCE, files, build, deadline)
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        return 0


def search(
    engine: Any, project: str, query: str, limit: int, source: str = SOURCE
) -> list[Pointer]:
    terms = query_terms(query)
    with engine.connect(project) as db:
        return [pointer for pointer, _ in search_source(db, source, terms, limit)]


# People files (spec §5.7, walls §4.6): `<company>/people/*.md` with a `Scope:` line become
# person pointers in the index of every project of that company, and of no other space; a
# personal repo's own `.project-memory/people/*.md` only in that repo (spaces.notes_space).
PEOPLE_SOURCE = "person"
_SCOPE_LINE = re.compile(r"(?m)^Scope:\s*\S")


def _people_display(path: Path, space: Any) -> str:
    """`~/…` under HOME, else `<space folder>/people/<name>`: never an absolute machine path."""
    try:
        return "~/" + path.resolve().relative_to(Path.home().resolve()).as_posix()
    except (OSError, RuntimeError, ValueError):
        return f"{Path(space.root).name}/{Path(space.people_dir).name}/{path.name}"


def people_files(space: Any) -> dict[str, Path]:
    """Candidate people files of `space`, keyed by display path; only stats, never reads.

    Plain `.md` files directly in the space's people folder, at most MAX_DOC_FILES. Symlinks
    are skipped, and every file must pass the repo-doc gate (`_vetted`: in the folder, not a
    secret, a regular single-link file within MAX_FILE_BYTES). A sealed space, or a people
    folder that really lies in another space, has none. The `Scope:` line is checked by
    build_person when a file is (re)built, so unchanged files are never re-read.
    """
    from .retrieval import in_space, sealed

    if sealed(space):
        return {}
    folder = Path(space.people_dir)
    found: dict[str, Path] = {}
    try:
        if not folder.is_dir() or not in_space(space, folder):
            return {}
        resolved_folder = folder.resolve()
        with os.scandir(folder) as listing:
            # Bounded: only the first MAX_DOC_FILES names (sorted) are vetted at all.
            names = heapq.nsmallest(
                MAX_DOC_FILES,
                (
                    entry.name
                    for entry in listing
                    if entry.name.lower().endswith(".md") and not entry.is_symlink()
                ),
            )
    except (OSError, RuntimeError, ValueError):
        return {}
    for name in names:
        path = folder / name
        if _vetted(path, resolved_folder) is not None:
            found[_people_display(path, space)] = path
    return found


def build_person(relative: str, path: Path, space: Any) -> list[Chunk]:
    """Person chunks of one people file, read through read_vetted; none without `Scope:`.

    The file must still lie in `space` (realpath) just before and just after the read, so a
    people folder swapped for a link into another space after listing is refused.
    """
    from .retrieval import in_space

    if not in_space(space, path):
        raise OSError("people file is outside its space")
    text = read_vetted(path, Path(space.people_dir))
    if not in_space(space, path):
        raise OSError("people file moved out of its space while it was read")
    if not _SCOPE_LINE.search(_unfenced(text)):
        return []
    return [
        replace(chunk, kind=PEOPLE_SOURCE, level="people")
        for chunk in chunk_markdown(relative, text)
    ]


# metadata key: the space id the person rows were built for, written with the rows.
PEOPLE_SPACE_KEY = "people_space"


def people_space(engine: Any, project: str) -> str | None:
    """Id of the space the project's root lies in now; None when it cannot be decided."""
    from . import spaces

    try:
        with spaces.one_view():
            return str(spaces.space_for_path(engine.project_root(project)).id)
    except Exception:  # noqa: BLE001 - fail closed: no people rather than a wrong space's
        return None


def _purge_people(engine: Any, project: str, space_id: str | None) -> None:
    """After a failed sync: drop every person row unless they were built for `space_id`."""
    try:
        with engine.connect(project) as db:
            row = db.execute("SELECT value FROM metadata WHERE key=?", (PEOPLE_SPACE_KEY,))
            stamp = row.fetchone()
            if space_id is not None and stamp is not None and stamp[0] == space_id:
                return
            sync_source(db, PEOPLE_SOURCE, {}, lambda *_args: [])
            db.execute("DELETE FROM metadata WHERE key=?", (PEOPLE_SPACE_KEY,))
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        pass  # ranking still refuses rows whose stamp is not the project's current space


def refresh_people(engine: Any, project: str, deadline: float | None = None) -> int:
    """Index the people files of the project's own space, never another space's (spec §4.6).

    Bounded like `refresh` (MAX_DOC_FILES, MAX_FILE_BYTES, `deadline`); unchanged files are
    skipped by sync_source; a missing folder reads nothing and drops old rows. The rows are
    stamped with their space id in the same transaction; a failed sync purges rows of another
    space. Never raises.
    """
    from . import spaces

    deadline = refresh_deadline() if deadline is None else deadline
    space_id: str | None = None
    try:
        with spaces.one_view():
            root = engine.project_root(project)
            # A company's shared people folder, or this personal repo's own (ADR 0015).
            space = spaces.notes_space(spaces.space_for_path(root), root)
            space_id = str(space.id)
            files = people_files(space)

        def build(relative: str, path: Path) -> list[Chunk]:
            return build_person(relative, path, space)

        with engine.connect(project) as db:
            changed = sync_source(db, PEOPLE_SOURCE, files, build, deadline)
            db.execute(
                "INSERT OR REPLACE INTO metadata(key,value) VALUES(?,?)",
                (PEOPLE_SPACE_KEY, space_id),
            )
            return changed
    except (OSError, ValueError, RuntimeError, sqlite3.Error):
        _purge_people(engine, project, space_id)
        return 0


def search_people_source(
    db: sqlite3.Connection, space_id: str | None, terms: list[str], limit: int
) -> list[tuple[Pointer, float]]:
    """search_source over person rows, only when they were built for `space_id` (fail closed)."""
    if space_id is None:
        return []
    stamp = db.execute("SELECT value FROM metadata WHERE key=?", (PEOPLE_SPACE_KEY,)).fetchone()
    if stamp is None or stamp[0] != space_id:
        return []
    return search_source(db, PEOPLE_SOURCE, terms, limit)
