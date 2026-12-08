"""Project-local client coexistence settings; never alter global plugin state."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def configure_enrolled_project(root: Path) -> dict[str, Any]:
    """Disable overlapping Claude-Mem capture only for a verified enrolled root.

    Claude supports local enabledPlugins overrides (settings-reference#enabledplugins).
    A currently running Claude session may need restart before plugin hooks unload.
    """
    root = root.expanduser().resolve(strict=True)
    if not (root / ".project-memory/project.json").is_file():
        raise ValueError("Project is not enrolled")
    folder = root / ".claude"
    path = folder / "settings.local.json"
    if folder.is_symlink() or path.is_symlink():
        raise ValueError("Refusing to change symlinked project-local settings")
    data = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(data, dict) or not isinstance(data.get("enabledPlugins", {}), dict):
        raise TypeError("Invalid project-local settings or enabledPlugins map")
    data.setdefault("enabledPlugins", {})["claude-mem@thedotmack"] = False
    content = json.dumps(data, indent=2) + "\n"
    if path.exists() and path.read_text() == content:
        return {"changed": False, "restart_required": False, "path": str(path)}
    # Ignore the exact machine-local settings/backup/temp files BEFORE creating any.
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--git-path", "info/exclude"],
        capture_output=True,
        text=True,
        check=False,
    )
    ignore = root / ".gitignore"
    if result.returncode == 0:
        ignore = (root / result.stdout.strip()).resolve()
    existing = ignore.read_text() if ignore.exists() else ""
    patterns = [
        "/.claude/settings.local.json",
        "/.claude/settings.local.json.pre-project-context",
        "/.claude/settings.local.json.project-context-*",
    ]
    additions = [pattern for pattern in patterns if pattern not in existing.splitlines()]
    if additions:
        ignore.parent.mkdir(parents=True, exist_ok=True)
        with ignore.open("a") as handle:
            handle.write(
                ("\n" if existing and not existing.endswith("\n") else "")
                + "\n".join(additions)
                + "\n"
            )
    folder.mkdir(exist_ok=True)
    backup = folder / "settings.local.json.pre-project-context"
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)
        backup.chmod(0o600)
    fd, temporary = tempfile.mkstemp(prefix="settings.local.json.project-context-", dir=folder)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(content)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {"changed": True, "restart_required": True, "path": str(path)}
