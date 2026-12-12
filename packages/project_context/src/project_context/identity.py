"""Path-only registry, enrollment and session associations."""

import json
import os
import sqlite3
import subprocess
import uuid
from pathlib import Path
from typing import Any

from .models import json_text


def default_registry_dir() -> Path:
    """The registry every client, hook and the session card use unless told otherwise."""
    return (Path.home() / ".local/share/project-context").resolve()


class Identity:
    def __init__(self, registry_dir: Path | None = None):
        self.registry_dir = (registry_dir or default_registry_dir()).resolve()
        self.registry_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.registry = self.registry_dir / "registry.sqlite"
        with sqlite3.connect(self.registry) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS projects(project_id TEXT PRIMARY KEY,root TEXT UNIQUE,name TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS bindings(client TEXT,session_id TEXT,project_id TEXT,PRIMARY KEY(client,session_id))"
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
        git = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=False,
        )
        if git.returncode == 0:
            common = (root / git.stdout.strip()).resolve()
            if common.name == ".git" and common.parent != root:
                root = common.parent
                self.admit_root(root)  # the main checkout is what gets written
            tracked = subprocess.run(
                ["git", "-C", str(root), "ls-files", "--", ".project-memory"],
                capture_output=True,
                text=True,
                check=True,
            )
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
        ignore = root / ".gitignore"
        existing = ignore.read_text() if ignore.exists() else ""
        if "/.project-memory/" not in existing.splitlines():
            with ignore.open("a") as handle:
                handle.write(
                    ("\n" if existing and not existing.endswith("\n") else "")
                    + "/.project-memory/\n"
                )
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
        return {
            "project_id": project_id,
            "root": str(root),
            "name": name or root.name,
            "status": "registered",
        }

    def bind_session(self, client: str, session_id: str, project_id: str) -> dict[str, Any]:
        self.project_root(project_id)
        with sqlite3.connect(self.registry) as db:
            db.execute(
                "INSERT INTO bindings VALUES(?,?,?) ON CONFLICT(client,session_id) DO UPDATE SET project_id=excluded.project_id",
                (client, session_id, project_id),
            )
        return {"status": "bound", "project_id": project_id}

    def resolve_project(
        self,
        client: str,
        session_id: str,
        explicit_ref: str | None = None,
        workspace_roots: list[str | Path] | None = None,
    ) -> dict[str, Any]:
        projects = self.projects()
        matches = []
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
            if not matches:
                roots = [Path(r).expanduser().resolve() for r in workspace_roots or []]
                matches = [
                    p
                    for p in projects
                    if any(r == Path(p["root"]) or Path(p["root"]) in r.parents for r in roots)
                ]
        if not explicit_ref and len(matches) > 1:
            # A registered nested project is authoritative for its own workspace;
            # multiple independent workspace roots remain ambiguous.
            matches = [
                p
                for p in matches
                if not any(
                    p["project_id"] != other["project_id"]
                    and Path(p["root"]) in Path(other["root"]).parents
                    for other in matches
                )
            ]
        if len(matches) == 1:
            self.bind_session(client, session_id, matches[0]["project_id"])
            return dict(matches[0], status="resolved")
        return {
            "status": "needs_project",
            "candidates": [{"project_id": p["project_id"], "name": p["name"]} for p in matches],
        }
