"""Spaces (spec §4): which company folder, or the personal space, a path or session is in."""

import contextlib
import contextvars
import json
import os
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Callable, Hashable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from . import space_layout


@dataclass(frozen=True)
class Space:
    id: str
    kind: str  # "company" | "personal"
    root: Path
    people_dir: Path
    notes_dir: Path
    daily_dir: Path


def make_space(space_id: str, kind: str, root: Path) -> Space:
    return Space(space_id, kind, root, root / "people", root / "notes", root / "notes" / "daily")


def state_path() -> Path:
    """~/.project-context without creating it: the one place the location is computed."""
    return Path.home() / space_layout.STATE_DIR


def state_dir() -> Path:
    """~/.project-context (HOME-relative, created 0700 on demand). Shared by all parts:
    config.toml and space pins (P2), profile.md (P3/P4), context-off (P5), health.json (P6)."""
    path = state_path()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if stat.S_IMODE(path.stat().st_mode) != 0o700:
        path.chmod(0o700)
    return path


_SCOPE: contextvars.ContextVar[dict[Hashable, Any] | None] = contextvars.ContextVar(
    "spaces_scope", default=None
)


@contextlib.contextmanager
def one_view() -> Iterator[None]:
    """Inside this block the work root, its survey, folder identities and markers are each
    looked up once (one wall decision). Folders change between tool calls, so the view never
    outlives the block; outside a block nothing is remembered. A nested block shares the
    outer block's view (one tool call: the guard's gate, pin lookup and wall decision)."""
    if _SCOPE.get() is not None:
        yield
        return
    token = _SCOPE.set({})
    try:
        yield
    finally:
        _SCOPE.reset(token)


def once(key: Hashable, compute: Callable[[], Any]) -> Any:
    """compute(), remembered under key for the rest of the current one_view block."""
    scope = _SCOPE.get()
    if scope is None:
        return compute()
    if key not in scope:
        scope[key] = compute()
    return scope[key]


def work_root() -> Path:
    root: Path = once(
        "work_root", lambda: space_layout.work_root(state_dir(), Path.home(), os.environ)
    )
    return root


def current_survey() -> space_layout.Survey:
    """space_layout.survey of the work root (once per one_view block)."""
    found: space_layout.Survey = once("survey", lambda: space_layout.survey(work_root()))
    return found


def folder_identity(path: Path | str, strict: bool = False) -> tuple[int, int] | None:
    """space_layout.identity, remembered for the one_view block (strict errors included)."""

    def compute() -> tuple[tuple[int, int] | None, OSError | None]:
        try:
            return space_layout.identity(path, strict=True), None
        except OSError as error:
            return None, error

    key, error = once(("identity", str(path)), compute)
    if error is not None and strict:
        raise error
    return key  # type: ignore[no-any-return]


def personal_space() -> Space:
    root = work_root() / space_layout.PERSONAL_FOLDER
    return make_space(space_layout.PERSONAL_ID, "personal", root)


def list_spaces() -> list[Space]:
    """Legitimate spaces plus personal; personal is always listed, so an unreadable work root
    gives `["personal"]` (every path under that work root is still walled, see marker_space)."""
    return [
        make_space(entry["id"], entry["kind"], Path(entry["root"]))
        for entry in space_layout.scan(work_root())
    ]


def marker_space(path: Path) -> Space | None:
    """Space of the nearest `.company` entry at or above path, read as given (no realpath).

    Only a legitimate marker (a valid one in a direct child of the work root, with an id no
    other folder shares) yields a real space. Any other entry named `.company` (nested,
    outside the work root, duplicated id, invalid, a directory or a dangling symlink) walls
    its folder off under an id that no valid space can have (fail closed). Everything inside
    a folder the survey walled (an unreadable work root or top-level entry, or nested
    candidates) is walled too,
    whatever markers lie below it.
    """
    survey = current_survey()
    folders = (path, *path.parents)
    if survey.walled:
        walled_paths = set(survey.walled)
        for folder in reversed(folders):  # outermost wall wins
            if str(folder) in walled_paths or folder_identity(folder) in survey.walled_keys:
                return make_space("invalid:" + str(folder), "company", folder)
    return _nearest_marker(path, survey)


def _nearest_marker(folder: Path, survey: space_layout.Survey) -> Space | None:
    """The marker walk of marker_space; each folder is looked at once per one_view block."""

    def compute() -> Space | None:
        if os.path.lexists(folder / space_layout.MARKER):
            entry = space_layout.read_marker(folder)
            key = folder_identity(folder)
            known = survey.legitimate.get(key) if key is not None else None
            if entry is None or known is None or known["id"] != entry["id"]:
                return make_space("invalid:" + str(folder), "company", folder)
            return make_space(entry["id"], entry["kind"], folder)
        parent = folder.parent
        return None if parent == folder else _nearest_marker(parent, survey)

    found: Space | None = once(("marker", str(folder)), compute)
    return found


def space_for_path(path: Path) -> Space:
    """The realpath decides: a repo symlinked into a company folder stays where it really is."""
    resolved = Path(os.path.realpath(os.path.expanduser(str(path))))
    return marker_space(resolved) or personal_space()


def same_space(a: Path, b: Path) -> bool:
    return space_for_path(a).id == space_for_path(b).id


def client_config_dir(client: str) -> Path:
    """Active client folder: CLAUDE_CONFIG_DIR / CODEX_HOME (a company cabinet) or the default."""
    return space_layout.client_home(client, Path.home(), os.environ)


def cabinet_dirs(space: Space) -> dict[str, Path]:
    """Per-client cabinets of a company space; the personal space uses the main folders."""
    if space.kind != "company":
        return {}
    return {
        client: space_layout.cabinet(client, Path.home(), space.id)
        for client in space_layout.CLIENT_HOMES
    }


def shared_config_paths() -> list[Path]:
    """Shared tooling inside the main client folders (space_layout.SHARED_CONFIG)."""
    home = Path.home()
    return [
        home / space_layout.CLIENT_HOMES[client][1] / item
        for client, items in space_layout.SHARED_CONFIG.items()
        for item in items
    ]


def _reachable_roots() -> list[Path]:
    """Folders outside every space that any session may name: scratch, devices, system and
    toolchain read paths, shared client tooling and the cabinet folders."""
    from . import shell_words

    home = Path.home()
    roots = [Path(root) for root in shell_words.SCRATCH_ROOTS]
    roots += [Path(root) for root in (*space_layout.DEVICES, *space_layout.SYSTEM_READ)]
    roots += [home / relative for relative in space_layout.HOME_READ]
    roots += shared_config_paths()
    roots += [home / item[2] for item in space_layout.CLIENT_HOMES.values()]
    return roots


CLI_BASE_REFUSED = (
    "Refused: while space walls exist, project-context reads the memory of the space its "
    "folder is in, and {path} is not a space folder or a normal project folder (it is a "
    "scratch, system, shared-tool, cabinet or home folder that any session can reach). Run it "
    "from the project's own folder."
)


def cli_base_refusal(base: Path) -> str | None:
    """Why the CLI may not take its space from `base` while walls exist, else None.

    Personal is every folder outside a company, so the personal space stays usable from its
    normal folders (any repository). Refused are the folders a company session can reach
    outside its own space, where a text-guard miss could land: `/`, the home folder and
    every folder above the work root, scratch roots, devices, system and toolchain paths,
    shared client tooling and the cabinets. A folder inside a space (company, personal or
    walled) is never refused here: its own space (or seal) decides."""
    real = Path(os.path.realpath(os.path.expanduser(str(base))))
    if marker_space(real) is not None:
        return None
    personal = Path(os.path.realpath(personal_space().root))
    if real == personal or personal in real.parents:
        return None
    above = Path(os.path.realpath(work_root()))
    home = Path(os.path.realpath(Path.home()))
    if real in (home, above) or real in above.parents:
        return CLI_BASE_REFUSED.format(path=base)
    for root in _reachable_roots():
        resolved = Path(os.path.realpath(root))
        if real == resolved or resolved in real.parents:
            return CLI_BASE_REFUSED.format(path=base)
    # Entries of shared tooling may be links into a repository (~/.claude/skills/<x> ->
    # <repo>/home/skills/<x>): their real folders are reachable through the link too.
    for entry in _linked_entries():
        if real == entry or entry in real.parents:
            return CLI_BASE_REFUSED.format(path=base)
    return None


def _linked_entries() -> set[Path]:
    """Realpaths of the direct entries of shared client tooling and HOME_READ folders."""
    home = Path.home()
    folders = [*shared_config_paths(), *(home / rel for rel in space_layout.HOME_READ)]
    found: set[Path] = set()
    for folder in folders:
        try:
            entries = list(os.scandir(folder)) if folder.is_dir() else []
        except OSError:
            continue
        found.update(Path(os.path.realpath(entry.path)) for entry in entries)
    return found


NO_CABINET = (
    "company space '{space}' is running without its own {client} cabinet: this session uses "
    "the shared client folder (its settings, memory and skills). Start the client with "
    "{variable} set to the space's cabinet (see docs/PROJECT_CONTEXT.md)"
)


def cabinet_notice(space: Space | None, client: str) -> str | None:
    """A notice (never a denial) when a company session's active client folder is not that
    space's own cabinet; None for personal, sealed or unpinned sessions."""
    if space is None or space.kind != "company" or space.id.startswith("invalid:"):
        return None
    own = cabinet_dirs(space).get(client)
    if own is None:
        return None
    active = client_config_dir(client)
    if os.path.normpath(active) == os.path.normpath(own):
        return None
    key = folder_identity(active)
    if key is not None and key == folder_identity(own):
        return None
    variable = space_layout.CLIENT_HOMES[client][0]
    return NO_CABINET.format(space=space.id, client=client, variable=variable)


_PIN_KINDS = ("company", "personal")
# Walled ids for a pin that cannot be trusted: a damaged record or file, or a store that is
# busy (locked) or cannot be opened. Both fail closed; they differ only in what the user is told.
PIN_CORRUPT = "invalid:pin-corrupt"
PIN_STORE_UNAVAILABLE = "invalid:pin-store-unavailable"
PIN_READ_TIMEOUT = 1.0  # seconds a pin lookup (every tool call) waits for a locked store


def _pins(timeout: float = 5) -> sqlite3.Connection:
    db = sqlite3.connect(state_dir() / "spaces.sqlite", timeout=timeout)
    db.execute(
        "CREATE TABLE IF NOT EXISTS pins(client TEXT,session TEXT,record TEXT,pinned_at TEXT,"
        "PRIMARY KEY(client,session))"
    )
    return db


def pin_space(
    engine: Any, project: str | None, client: str, session: str, cwd: str | None
) -> Space:
    """Record the session's space; later calls are walled to it. Called at SessionStart, or by
    the wall guard on the session's first tool call when no pin exists yet.

    engine/project are part of the shared contract and unused: pins live in state_dir().
    A walled folder pins its `invalid:` id; it is never upgraded to personal.
    """
    del engine, project
    start = os.environ.get("CLAUDE_PROJECT_DIR") if client == "claude-code" else None
    start = start or cwd
    space = space_for_path(Path(start)) if start else personal_space()
    record = json.dumps({"id": space.id, "kind": space.kind, "root": str(space.root)})
    with contextlib.closing(_pins()) as db, db:
        db.execute(
            "INSERT INTO pins VALUES(?,?,?,datetime('now')) ON CONFLICT(client,session) "
            "DO UPDATE SET record=excluded.record,pinned_at=excluded.pinned_at",
            (client, session, record),
        )
    os.chmod(state_dir() / "spaces.sqlite", 0o600)
    return space


def pinned_space(engine: Any, project: str | None, client: str, session: str) -> Space | None:
    """The space pinned for the session (at SessionStart or on its first tool call), exactly
    as recorded; None when nothing was pinned.

    Fails closed: a busy (locked) store, or one that cannot be opened, yields the walled
    PIN_STORE_UNAVAILABLE space after PIN_READ_TIMEOUT; a damaged file or record yields
    PIN_CORRUPT. The stored root wins over the live one, so a pin never follows a renamed or
    taken-over folder, and survives a marker removed mid-session.
    """
    del engine, project
    try:
        with contextlib.closing(_pins(PIN_READ_TIMEOUT)) as db:
            row = db.execute(
                "SELECT record FROM pins WHERE client=? AND session=?", (client, session)
            ).fetchone()
    except (sqlite3.OperationalError, OSError):
        return _walled_pin(PIN_STORE_UNAVAILABLE)
    except sqlite3.Error:
        return _corrupt_pin()
    if row is None:
        return None
    try:
        record = json.loads(row[0])
    except (TypeError, ValueError):
        return _corrupt_pin()
    if not isinstance(record, dict):
        return _corrupt_pin()
    space_id, kind, root = record.get("id"), record.get("kind"), record.get("root")
    if (
        not isinstance(space_id, str)
        or not space_id
        or kind not in _PIN_KINDS
        or not isinstance(root, str)
        or not os.path.isabs(root)
    ):
        return _corrupt_pin()
    return make_space(space_id, kind, Path(root))


def _corrupt_pin() -> Space:
    return _walled_pin(PIN_CORRUPT)


def _walled_pin(space_id: str) -> Space:
    try:
        root = state_dir()
    except OSError:
        root = state_path()
    return make_space(space_id, "company", root)


INSTALLER_ENV = "PROJECT_CONTEXT_INSTALLER"


class SettingsStatus(str):
    """Outcome word of the installer run ("generated", "pending: ...", "failed: ...") that
    also carries the installer's own messages (warnings such as the Codex fallback note)."""

    notes: list[str]

    def __new__(cls, status: str, notes: list[str] | None = None) -> Self:
        text = super().__new__(cls, status)
        text.notes = list(notes or [])
        return text


def _installer() -> Path | None:
    """install-environment.py of the editable checkout (or $PROJECT_CONTEXT_INSTALLER)."""
    configured = os.environ.get(INSTALLER_ENV)
    if configured:
        path = Path(configured)
    else:
        path = Path(__file__).resolve().parents[4] / "scripts/install-environment.py"
    return path if path.is_file() else None


def _generate_settings() -> str:
    """Installer-owned settings for every space (spec §4.4: journaled, removable by --unlink)."""
    installer = _installer()
    if installer is None:
        return SettingsStatus(
            "pending: installer not found",
            [
                (
                    "No walls or cabinets were written for this space: install-environment.py "
                    "was not found. From the ClaudeCode checkout run: "
                    "python3 scripts/install-environment.py --spaces-only "
                    f"--profile-root {shlex.quote(str(Path.home()))} "
                    f"(or set {INSTALLER_ENV} to the installer path and repeat this command)."
                )
            ],
        )
    try:
        result = subprocess.run(
            [sys.executable, str(installer), "--spaces-only", "--profile-root", str(Path.home())],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return SettingsStatus("failed: " + type(error).__name__ + ": " + str(error))
    notes = result.stdout.strip().splitlines()
    errors = result.stderr.strip().splitlines()
    if result.returncode != 0:
        return SettingsStatus("failed: " + ("; ".join(errors) or "installer error"), notes)
    return SettingsStatus("generated", notes + errors)


def _folder_name(value: str) -> str:
    if value in {"", ".", ".."} or "/" in value or value.startswith("."):
        raise ValueError("The space name must be a plain folder name")
    return value


def _refuse_nested(root: Path) -> None:
    """Nothing may be written into another space: the real location of the new folder and
    each of its ancestors must hold no marker (a symlink is followed, as survey does)."""
    real = Path(os.path.realpath(str(root)))
    for folder in (real, *real.parents):
        if os.path.lexists(folder / space_layout.MARKER):
            raise ValueError(f"{root} would sit inside the space or marker at {folder}")
    survey = current_survey()
    work = str(Path(os.path.realpath(str(work_root()))))
    if work in survey.walled or folder_identity(work_root()) in survey.walled_keys:
        raise ValueError(f"The work root {work_root()} cannot be read; fix it first")


def _confirm_legitimate(root: Path, space_id: str) -> bool:
    """survey's own verdict (fresh, never cached) on whether root is a legitimate space."""
    key = space_layout.identity(root)
    entry = space_layout.survey(work_root()).legitimate.get(key) if key is not None else None
    return entry is not None and entry["id"] == space_id


def _undo(created: list[Path]) -> None:
    """Remove only what this command created (new empty folders, its own marker)."""
    for path in reversed(created):
        try:
            path.unlink() if path.is_file() or path.is_symlink() else path.rmdir()
        except OSError:
            pass


def create_space(space_id: str, name: str | None = None) -> dict[str, Any]:
    """Create <work root>/<name or id> as a space and have the installer write its walls.

    Idempotent for an existing space of the same id; never overwrites a marker or removes
    anything (a failed installer run leaves the folder in place).
    """
    if not space_layout.valid_id(space_id):
        raise ValueError(
            "Space ids are 1-40 lowercase letters, digits or '-', starting alphanumeric"
        )
    kind = "personal" if space_id == space_layout.PERSONAL_ID else "company"
    if name is not None:
        _folder_name(name)
    folder = space_layout.PERSONAL_FOLDER if kind == "personal" else _folder_name(name or space_id)
    if kind == "company" and folder.lower() == space_layout.PERSONAL_FOLDER.lower():
        raise ValueError(f"'{folder}' is reserved for the personal space")
    root = work_root() / folder
    space_layout.plain_path(str(root))  # walls cannot be written for glob or control characters
    if root.is_symlink() and not root.exists():
        raise ValueError(f"{root} is a symlink to a missing folder; remove it or pick another name")
    here = folder_identity(root)
    for existing in space_layout.scan(work_root()):
        other_root = Path(existing["root"])
        if (
            existing["id"] == space_id
            and (other_root / space_layout.MARKER).is_file()
            and (here is None or folder_identity(other_root) != here)
        ):
            raise ValueError(f"Space '{space_id}' already exists at {other_root}")
    marker = root / space_layout.MARKER
    existing_space = marker.exists()
    if existing_space:
        entry = space_layout.read_marker(root)
        if entry is None or entry["id"] != space_id:
            raise ValueError(f"{root} already holds a different space marker")
    elif root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise ValueError(
            f"{root} exists, is not empty and has no {space_layout.MARKER} marker; "
            "move your files or pick another --name"
        )
    if not existing_space:
        _refuse_nested(root)
    created: list[Path] = []
    if not root.exists():
        root.mkdir(parents=True)
        created.append(root)
    if not existing_space:
        marker.write_text(space_layout.marker_text(space_id, name or folder, kind))
        created.append(marker)
    for sub in space_layout.SUBDIRS:
        if not (root / sub).exists():
            (root / sub).mkdir(parents=True)
            created.append(root / sub)
    if not _confirm_legitimate(root, space_id):
        if not existing_space:
            _undo(created)
        raise ValueError(
            f"{root} would not be a valid space (it is nested in, or shared with, another "
            "space or folder); nothing was set up"
        )
    status = _generate_settings()
    result: dict[str, Any] = {
        "id": space_id,
        "kind": kind,
        "root": str(root),
        "existing": existing_space,
        "settings": str(status),
    }
    notes = list(getattr(status, "notes", []))
    if notes:
        result["notes"] = notes
    if status.startswith("failed"):
        raise RuntimeError(
            f"Space folder {root} is ready but its settings were not written ({status}); "
            "it was kept. Fix the problem and run the command again."
            + "".join(" " + note for note in notes)
        )
    if kind == "company":
        listed = {"id": space_id, "name": name or folder, "kind": kind, "root": str(root)}
        if shutil.which("direnv") is None:
            alternative = space_layout.shell_alternative(listed, Path.home())
            result["direnv"] = "direnv not found; in each new shell run: " + alternative
        else:
            result["direnv"] = "run once: direnv allow " + shlex.quote(str(root))
    return result


def describe_spaces() -> list[dict[str, Any]]:
    active = space_for_path(Path.cwd()).id
    return [
        {
            "id": entry["id"],
            "name": entry["name"],
            "kind": entry["kind"],
            "root": entry["root"],
            "exists": Path(entry["root"]).is_dir(),
            "active": entry["id"] == active,
        }
        for entry in space_layout.scan(work_root())
    ]
