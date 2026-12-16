"""Path-only registry, enrollment and session associations."""

import json
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from . import git_tools, space_layout
from .models import json_text

# The container scan (ADR 0014) looks this many levels below a folder, reads at most this many
# entries per level, and never enters these folders (hidden folders are skipped as well).
CONTAINER_SCAN_DEPTH = 2
CONTAINER_SCAN_ENTRIES = 200
CONTAINER_SKIP = frozenset({"node_modules"})
# Folders of HOME that hold everything and are never one project.
CONTAINER_HOME_FOLDERS = ("", "Documents", "Desktop", "Downloads")


def default_registry_dir() -> Path:
    """The registry every client, hook and the session card use unless told otherwise."""
    return (Path.home() / space_layout.REGISTRY_DIR).resolve()


def _has_repo_below(root: Path) -> bool:
    """A git repository CONTAINER_SCAN_DEPTH levels or fewer below root (bounded scan)."""
    level = [root]
    for _ in range(CONTAINER_SCAN_DEPTH):
        below: list[Path] = []
        budget = CONTAINER_SCAN_ENTRIES
        for folder in level:
            if budget <= 0:
                break
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        budget -= 1
                        if budget < 0:
                            break
                        if entry.name.startswith(".") or entry.name in CONTAINER_SKIP:
                            continue
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        child = Path(entry.path)
                        if (child / ".git").exists():
                            return True
                        below.append(child)
            except OSError:
                continue
        level = below
    return False


def container_reason(root: Path, registered_roots: Any = ()) -> str | None:
    """Why `root` is a container of projects rather than a project; None when it is not.

    A container is not a git work-tree root and holds projects: a git repository (or, given
    `registered_roots`, a registered project) up to CONTAINER_SCAN_DEPTH levels below it, or it
    is HOME, a standard HOME folder or a filesystem root. Auto-enrollment refuses containers;
    explicit register warns; doctor flags registered ones (ADR 0014).
    """
    root = Path(root)
    if (root / ".git").exists():
        return None
    home = Path.home().resolve()
    if root.parent == root:
        return "a filesystem root"
    if root in {(home / name).resolve() for name in CONTAINER_HOME_FOLDERS}:
        return "your home folder or one of its standard folders"
    for other in registered_roots:
        if root in Path(other).parents:
            return "a folder holding registered projects"
    if _has_repo_below(root):
        return "a folder holding git repositories"
    return None


def container_warning(root: Path, reason: str) -> str:
    return (
        f"{root} is a container ({reason}), not a project: its chats would mix unrelated work. "
        "Register each project inside it instead; undo with project-context retire <id>."
    )


def _in_workspace(projects: list[dict[str, Any]], roots: list[Path]) -> list[dict[str, Any]]:
    """Projects whose root is, or contains, one of the workspace roots."""
    return [
        p
        for p in projects
        if any(r == Path(p["root"]) or Path(p["root"]) in r.parents for r in roots)
    ]


def _innermost(matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop every project that contains another match: a registered nested project is
    authoritative for its own workspace."""
    return [
        p
        for p in matches
        if not any(
            p["project_id"] != other["project_id"]
            and Path(p["root"]) in Path(other["root"]).parents
            for other in matches
        )
    ]


def _in_family(origin: dict[str, Any] | None, project: dict[str, Any]) -> bool:
    """Whether `project` is `origin` or a registered project nested inside it."""
    if origin is None:
        return False
    return origin["project_id"] == project["project_id"] or Path(origin["root"]) in (
        Path(project["root"]).parents
    )


# Registry tables holding a project's rows (unregister removes them, restore puts them back).
_PROJECT_TABLES = ("projects", "bindings", "binding_origins")


def ensure_ignored(root: Path, line: str) -> None:
    """Append `line` to root/.gitignore unless it is already one of its lines."""
    ignore = root / ".gitignore"
    existing = ignore.read_text() if ignore.exists() else ""
    if line not in existing.splitlines():
        with ignore.open("a") as handle:
            handle.write(("\n" if existing and not existing.endswith("\n") else "") + line + "\n")


class Identity:
    def __init__(self, registry_dir: Path | None = None):
        self.registry_dir = (registry_dir or default_registry_dir()).resolve()
        self.registry_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.registry = self.registry_dir / space_layout.REGISTRY_NAME
        with sqlite3.connect(self.registry) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS projects(project_id TEXT PRIMARY KEY,root TEXT UNIQUE,name TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS bindings(client TEXT,session_id TEXT,project_id TEXT,PRIMARY KEY(client,session_id))"
            )
            # The project a chat was bound to before its session folder moved it into a nested
            # project (ADR 0014): the move follows the folder back while it stays inside.
            db.execute(
                "CREATE TABLE IF NOT EXISTS binding_origins(client TEXT,session_id TEXT,project_id TEXT,PRIMARY KEY(client,session_id))"
            )
        self.registry.chmod(0o600)

    def projects(self) -> list[dict[str, Any]]:
        with sqlite3.connect(self.registry) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM projects")]

    def project_root(self, project_id: str) -> Path:
        for project in self.projects():
            if project["project_id"] == project_id:
                root = Path(project["root"])
                if not root.is_dir():
                    raise ValueError("Registered project is missing; register its moved path")
                return root
        raise ValueError("Unknown project ID")

    def admit_root(self, root: Path) -> None:
        """Raise ValueError when `root` may not be enrolled; called before register writes
        anything, for the given root and again for a linked worktree's main checkout."""

    def register(self, root: Path, name: str | None = None) -> dict[str, Any]:
        root = root.expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError("Project root must be a directory")
        self.admit_root(root)
        # Linked worktrees resolve to the main checkout and share its evidence store.
        git = git_tools.run(root, "rev-parse", "--git-common-dir")
        if git.returncode == 0:
            common = (root / git.stdout.strip()).resolve()
            if common.name == ".git" and common.parent != root:
                root = common.parent
                self.admit_root(root)  # the main checkout is what gets written
            tracked = git_tools.run(root, "ls-files", "--", ".project-memory", check=True)
            if tracked.stdout.strip():
                raise ValueError(
                    "Project memory is already tracked; remove it from Git before enrollment"
                )
        for protected in (
            root / ".gitignore",
            root / ".project-memory",
            root / ".project-memory/project.json",
            root / ".project-memory/memory.sqlite",
        ):
            if protected.is_symlink():
                raise ValueError("Project storage and ignore files cannot be symlinks")
        ensure_ignored(root, "/.project-memory/")
        memory = root / ".project-memory"
        memory.mkdir(mode=0o700, exist_ok=True)
        memory.chmod(0o700)
        identity_file = memory / "project.json"
        if identity_file.exists():
            data = json.loads(identity_file.read_text())
            project_id = str(uuid.UUID(data["project_id"]))
        else:
            project_id = str(uuid.uuid4())
            fd = os.open(identity_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(
                    json_text(
                        {"project_id": project_id, "schema_version": 1, "cloud_enabled": False}
                    )
                )
        with sqlite3.connect(self.registry) as db:
            old = db.execute(
                "SELECT root FROM projects WHERE project_id=?", (project_id,)
            ).fetchone()
            if old and Path(old[0]).exists() and Path(old[0]) != root:
                raise ValueError("Project identity copied to another existing root")
            db.execute(
                "INSERT INTO projects VALUES(?,?,?) ON CONFLICT(project_id) DO UPDATE SET root=excluded.root,name=excluded.name",
                (project_id, str(root), name or root.name),
            )
        result = {
            "project_id": project_id,
            "root": str(root),
            "name": name or root.name,
            "status": "registered",
        }
        # Deliberate, so allowed; but a container mixes unrelated work (ADR 0014).
        reason = container_reason(root, [p["root"] for p in self.projects()])
        if reason:
            result["warning"] = container_warning(root, reason)
        return result

    def project_bindings(self, project_id: str) -> int:
        """How many client sessions are bound to `project_id`."""
        with sqlite3.connect(self.registry) as db:
            row = db.execute(
                "SELECT COUNT(*) FROM bindings WHERE project_id=?", (project_id,)
            ).fetchone()
        return int(row[0])

    def unregister(self, project_id: str) -> dict[str, Any]:
        """Remove the project's registry row and its session bindings in one transaction.

        Returns the removed rows (`restore` puts them back); the store on disk is untouched.
        """
        removed: dict[str, Any] = {"project_id": project_id}
        with sqlite3.connect(self.registry) as db:
            for table in _PROJECT_TABLES:
                removed[table] = db.execute(
                    f"SELECT * FROM {table} WHERE project_id=?", (project_id,)
                ).fetchall()
                db.execute(f"DELETE FROM {table} WHERE project_id=?", (project_id,))
        return removed

    def restore(self, removed: dict[str, Any]) -> None:
        """Put back the rows `unregister` removed (retire undoes a failed store move)."""
        with sqlite3.connect(self.registry) as db:
            for table in _PROJECT_TABLES:
                for row in removed.get(table, []):
                    marks = ",".join("?" * len(row))
                    db.execute(f"INSERT OR REPLACE INTO {table} VALUES({marks})", tuple(row))

    def bind_session(self, client: str, session_id: str, project_id: str) -> dict[str, Any]:
        self.project_root(project_id)
        projects = {p["project_id"]: p for p in self.projects()}
        with sqlite3.connect(self.registry) as db:
            db.execute(
                "INSERT INTO bindings VALUES(?,?,?) ON CONFLICT(client,session_id) DO UPDATE SET project_id=excluded.project_id",
                (client, session_id, project_id),
            )
            origin = db.execute(
                "SELECT project_id FROM binding_origins WHERE client=? AND session_id=?",
                (client, session_id),
            ).fetchone()
            if origin and not _in_family(projects.get(origin[0]), projects[project_id]):
                # Bound outside the family the chat moved within: the move is over.
                db.execute(
                    "DELETE FROM binding_origins WHERE client=? AND session_id=?",
                    (client, session_id),
                )
        return {"status": "bound", "project_id": project_id}

    def session_projects(self, client: str, session_id: str) -> list[str]:
        """The project this session is bound to, then the one it moved from (if any)."""
        found = []
        with sqlite3.connect(self.registry) as db:
            for table in ("bindings", "binding_origins"):
                row = db.execute(
                    f"SELECT project_id FROM {table} WHERE client=? AND session_id=?",
                    (client, session_id),
                ).fetchone()
                if row and row[0] not in found:
                    found.append(row[0])
        return found

    def owner_of(self, path: str | Path) -> dict[str, Any] | None:
        """The innermost registered project whose root holds `path`, from the path alone
        (no session, no binding written); None outside every registered project."""
        matches = _innermost(_in_workspace(self.projects(), [Path(path).expanduser().resolve()]))
        return matches[0] if len(matches) == 1 else None

    def _follow(
        self, client: str, session_id: str, bound: dict[str, Any], roots: list[Path]
    ) -> tuple[dict[str, Any], str | None]:
        """Where the session folder takes a bound chat: (project, origin to remember).

        The family is the project the chat was bound to before any move (its origin) and the
        registered projects nested in it. Inside the family, the innermost project holding the
        folder wins, so a chat moves into a nested project and back out with its folder.
        A folder outside the family, or an ambiguous one, keeps the binding (ADR 0014).
        """
        projects = self.projects()
        with sqlite3.connect(self.registry) as db:
            row = db.execute(
                "SELECT project_id FROM binding_origins WHERE client=? AND session_id=?",
                (client, session_id),
            ).fetchone()
        origin = next((p for p in projects if row and p["project_id"] == row[0]), None)
        if origin is None or not _in_family(origin, bound):
            origin = bound
        family = [p for p in projects if _in_family(origin, p)]
        inside = _innermost(_in_workspace(family, roots))
        if len(inside) != 1 or inside[0]["project_id"] == bound["project_id"]:
            return bound, None
        return inside[0], origin["project_id"]

    def _remember_origin(self, client: str, session_id: str, origin: str) -> None:
        with sqlite3.connect(self.registry) as db:
            db.execute(
                "INSERT OR IGNORE INTO binding_origins VALUES(?,?,?)", (client, session_id, origin)
            )

    def resolve_project(
        self,
        client: str,
        session_id: str,
        explicit_ref: str | None = None,
        workspace_roots: list[str | Path] | None = None,
        bind: bool = True,
    ) -> dict[str, Any]:
        """The session's project. `workspace_roots` is the session folder (the hook cwd, the
        client's project dir or workspace root); a bound chat follows it between a project and
        the projects nested in it. bind=False answers the same question and writes nothing:
        the write gates use it, so a write target or a path in a command never moves a chat."""
        projects = self.projects()
        roots = [Path(r).expanduser().resolve() for r in workspace_roots or []]
        matches = []
        origin = None
        if explicit_ref:
            matches = [
                p for p in projects if explicit_ref in (p["project_id"], p["name"], p["root"])
            ]
        else:
            with sqlite3.connect(self.registry) as db:
                row = db.execute(
                    "SELECT project_id FROM bindings WHERE client=? AND session_id=?",
                    (client, session_id),
                ).fetchone()
            if row:
                matches = [p for p in projects if p["project_id"] == row[0]]
            if matches:
                # The stored binding wins, except that a registered project nested inside the
                # bound one is authoritative for its own workspace (ADR 0014).
                followed, origin = self._follow(client, session_id, matches[0], roots)
                matches = [followed]
            else:
                matches = _in_workspace(projects, roots)
        if not explicit_ref and len(matches) > 1:
            # Multiple independent workspace roots remain ambiguous.
            matches = _innermost(matches)
        if len(matches) == 1:
            if bind:
                if origin:
                    self._remember_origin(client, session_id, origin)
                self.bind_session(client, session_id, matches[0]["project_id"])
            return dict(matches[0], status="resolved")
        return {
            "status": "needs_project",
            "candidates": [{"project_id": p["project_id"], "name": p["name"]} for p in matches],
        }
