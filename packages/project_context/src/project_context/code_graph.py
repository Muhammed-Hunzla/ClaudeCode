"""Understand Anything code graph as a read-only pointer source.

Reads <project>/.ua/knowledge-graph.json (or the legacy .understand-anything location).
It never builds, refreshes or writes a graph: rebuilding costs tokens and is the user's
call (/understand). The context graph under .project-memory/context/.ua is a different
file (kind "knowledge") and is skipped.

A graph file is untrusted input (a cloned repository can ship a crafted one): it is opened
through the same vetted reader as project docs, size-capped, parsed defensively, and every
node field is type-checked, clipped and redacted. A node whose path is absolute, escapes the
project or names a secret file is dropped, so no locator ever points outside the project.
"""

import json
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import git_tools
from .docs_index import REFRESH_SECONDS, Chunk, read_vetted, sync_source
from .fs_safety import inside, is_secret_path
from .models import read_json_object
from .retrieval import LOCATOR_BYTES, clip

GRAPH_FILES = (".ua/knowledge-graph.json", ".understand-anything/knowledge-graph.json")
MAX_GRAPH_BYTES = 20 * 1024 * 1024
OVERVIEW_PARSE_BYTES = 8 * 1024 * 1024  # a larger graph is not parsed on the session-start path
HEAD_BYTES = 64 * 1024  # the prefix sniffed for "kind" in a graph too large to parse
MAX_NODES = 20_000
MAX_FIELD_CHARS = 2000  # summary budget in bytes; names, paths and tags have their own caps
NAME_BYTES = 200
TAG_BYTES = 40
MAX_TAGS = 20
MAX_LAYERS = 200
RAW_FIELD_CHARS = 20_000  # cut before redaction so a giant string is never scanned whole
SOURCE = "code"
CODE_GRAPH_KINDS = (None, "codebase")
REFRESH_HINT = "run /understand to refresh"
OVERVIEW_CHARS = 300
_DRIVE = re.compile(r"^[A-Za-z]:")
_HEX_HASH = re.compile(r"[0-9a-f]{7,64}")
_KIND = re.compile(r'"kind"\s*:\s*"([^"]{0,40})"')
_SEPARATORS = str.maketrans({"›": "-", "·": "-", "/": "-", "\\": "-"})
_MAX_LINE = 10**9


def _text(value: Any, limit: int) -> str:
    """A clipped, redacted, single-line string; anything that is not a string is empty."""
    return clip(value[:RAW_FIELD_CHARS], limit) if isinstance(value, str) else ""


def _label(value: Any, limit: int) -> str:
    """Like _text, but never path-like and without the locator separators, so a name or layer
    cannot forge a path or another locator field."""
    return _text(value, limit).translate(_SEPARATORS).lstrip("~. -")


def _unsafe_name(value: Any) -> bool:
    """A path-like name that points at a secret location: such a node is dropped."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    pathlike = "/" in text or "\\" in text or text.startswith("~")
    return pathlike and (
        is_secret_path(Path(text.replace("\\", "/"))) or text.startswith(("/", "~"))
    )


def _safe_path(value: Any) -> str | None:
    """The project-relative path, "" when absent, None when it is unsafe (drop the node)."""
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > 500 or "\x00" in text or "\\" in text:
        return None
    if text.startswith(("/", "~")) or _DRIVE.match(text):
        return None
    parts = text.split("/")
    if ".." in parts or is_secret_path(Path(text)):
        return None
    return "/".join(part for part in parts if part not in ("", "."))


def _candidates(root: Path) -> list[Path]:
    found: list[Path] = []
    resolved_root = root.resolve()
    for name in GRAPH_FILES:
        path = root / name
        try:
            if (
                path.is_file()
                and not path.is_symlink()
                and not path.parent.is_symlink()
                and inside(path, resolved_root)
                and not is_secret_path(path.resolve(), resolved_root)
            ):
                found.append(path)
        except (OSError, RuntimeError, ValueError):
            continue
    return found


def graph_files(root: Path) -> list[Path]:
    """Vetted graph files in preference order: the legacy directory when it exists, else .ua."""
    found = _candidates(root)
    legacy = root / GRAPH_FILES[1].split("/")[0]
    try:
        legacy_exists = legacy.is_dir()
    except OSError:
        legacy_exists = False
    return sorted(found, key=lambda path: (path.parent == legacy) != legacy_exists)


def graph_file(root: Path) -> Path | None:
    """The preferred graph inside the project, else None. Does not parse the file."""
    found = graph_files(root)
    return found[0] if found else None


def load(path: Path, root: Path | None = None) -> dict[str, Any] | None:
    """The parsed code graph, or None for anything unreadable, oversized or not a code graph."""
    try:
        text = read_vetted(path, root or path.parent.parent, ".json", MAX_GRAPH_BYTES)
        graph = json.loads(text)
    except (OSError, ValueError, RecursionError, MemoryError):
        return None
    if (
        not isinstance(graph, dict)
        or graph.get("kind") not in CODE_GRAPH_KINDS
        or not isinstance(graph.get("nodes"), list)
    ):
        return None
    return graph


def layer_index(graph: dict[str, Any]) -> dict[str, str]:
    names: dict[str, str] = {}
    layers = graph.get("layers")
    for layer in layers[:MAX_LAYERS] if isinstance(layers, list) else []:
        if not isinstance(layer, dict):
            continue
        label = _label(layer.get("name"), NAME_BYTES) or _label(layer.get("id"), NAME_BYTES)
        node_ids = layer.get("nodeIds")
        for node_id in node_ids if isinstance(node_ids, list) else []:
            if isinstance(node_id, str):
                names.setdefault(node_id, label)
    return names


def node_locator(node: dict[str, Any], layer: str) -> str:
    file_path = _text(_safe_path(node.get("filePath")), LOCATOR_BYTES)
    name = _label(node.get("name"), NAME_BYTES) or _label(node.get("id"), NAME_BYTES)
    kind = _label(node.get("type"), 16) or "code"
    # A node without a file never yields a path-like head: it is labelled `kind: name`.
    head = file_path or f"{kind}: {name}"
    if file_path and name and node.get("type") != "file":
        head = f"{file_path} › {name}"
    layer = _label(layer, NAME_BYTES)
    tail = [layer] if layer else []
    lines = node.get("lineRange")
    if (
        isinstance(lines, list)
        and len(lines) == 2
        and all(
            isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= _MAX_LINE for n in lines
        )
    ):
        tail.append(f"L{lines[0]}-L{lines[1]}")
    rest = "".join(" · " + part for part in tail)
    return clip(head, max(16, LOCATOR_BYTES - len(rest.encode()))) + rest


def chunks(graph: dict[str, Any]) -> list[Chunk]:
    layers = layer_index(graph)
    found: list[Chunk] = []
    for node in graph["nodes"]:
        if len(found) >= MAX_NODES:
            break
        if not isinstance(node, dict):
            continue
        name = _label(node.get("name"), NAME_BYTES)
        file_path = _safe_path(node.get("filePath"))
        if not name or file_path is None or _unsafe_name(node.get("name")):
            continue
        node = dict(node, name=name, filePath=file_path)
        node_id = node.get("id")
        layer = layers.get(node_id, "") if isinstance(node_id, str) else ""
        raw_tags = node.get("tags")
        tags = raw_tags[:MAX_TAGS] if isinstance(raw_tags, list) else []
        tag_text = " ".join(_text(tag, TAG_BYTES) for tag in tags)
        layer = _label(layer, NAME_BYTES)
        parts = (name, _text(node.get("summary"), MAX_FIELD_CHARS), tag_text, file_path, layer)
        found.append(
            Chunk(
                kind=_text(node.get("type"), 16) or "code",
                title=name,
                level="graph",
                locator=node_locator(node, layer),
                body="\n".join(part for part in parts if part),
            )
        )
    return found


def refresh(engine: Any, project: str) -> int:
    """Index the graph's nodes; bounded by MAX_GRAPH_BYTES, MAX_NODES and REFRESH_SECONDS."""
    try:
        root = engine.project_root(project)
        ordered = graph_files(root)
        files = {ordered[0].relative_to(root).as_posix(): ordered[0]} if ordered else {}

        def build(_relative: str, _path: Path) -> list[Chunk]:
            # The preferred graph first; the other location when it does not load.
            for candidate in ordered:
                graph = load(candidate, root)
                if graph:
                    return chunks(graph)
            return []

        with engine.connect(project) as db:
            return sync_source(db, SOURCE, files, build, time.monotonic() + REFRESH_SECONDS)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, KeyError):
        return 0


def _large_overview(root: Path, path: Path, size: int) -> str | None:
    """A size-only line for a graph too large to parse; the file is fully vetted and its
    first bytes must not declare a non-code kind."""
    head = read_vetted(path, root, ".json", MAX_GRAPH_BYTES, prefix=HEAD_BYTES)
    kind = _KIND.search(head)
    if not head.lstrip().startswith("{") or (kind and kind.group(1) not in CODE_GRAPH_KINDS):
        return None
    return clip(
        f"code graph {path.relative_to(root).as_posix()} · {size // (1024 * 1024)} MiB, not "
        "summarised here · /understand-chat explores it",
        OVERVIEW_CHARS,
    )


def overview(root: Path) -> str | None:
    """One line for the start card: layers, size and staleness. Never rebuilds or raises."""
    try:
        for path in graph_files(root):
            text = _overview_of(root, path)
            if text:
                return text
        return None
    except (OSError, ValueError, RuntimeError):
        return None


def _overview_of(root: Path, path: Path) -> str | None:
    try:
        size = path.stat().st_size
        if size > MAX_GRAPH_BYTES:
            return None
        if size > OVERVIEW_PARSE_BYTES:
            return _large_overview(root, path, size)
        graph = load(path, root)
        if graph is None:
            return None
        layers_raw = graph.get("layers")
        layers = [
            name
            for layer in (layers_raw[:MAX_LAYERS] if isinstance(layers_raw, list) else [])
            if isinstance(layer, dict) and (name := _label(layer.get("name"), NAME_BYTES))
        ]
        text = f"code graph {path.relative_to(root).as_posix()} · {len(graph['nodes'])} nodes"
        if layers:
            more = f" (+{len(layers) - 6})" if len(layers) > 6 else ""
            text += " · layers: " + ", ".join(layers[:6]) + more
        project = graph.get("project")
        built = _text(project.get("gitCommitHash"), 64) if isinstance(project, dict) else ""
        if _HEX_HASH.fullmatch(built):
            text += f" · built {built[:7]}"
            head = git_tools.head_sha(root, timeout=2)
            if head and not head.startswith(built):
                text += f" · HEAD {head[:7]}: stale, {REFRESH_HINT}"
        return clip(text, OVERVIEW_CHARS)
    except (OSError, ValueError, RuntimeError):
        return None


# ---------------------------------------------------------------- auto mode (session start, commits)
# Code maps run in auto mode in every code project (both clients): built once on the first
# session, then refreshed incrementally after commits by Understand Anything's own updater.
# Claude Code with the native plugin gets the refresh from the plugin's hooks; Codex, and Claude
# Code without the plugin, get the same instruction here.
AUTO_UPDATE_PROMPT = "~/.understand-anything-plugin/hooks/auto-update-prompt.md"
MIN_CODE_FILES = 5
CODE_SUFFIXES = frozenset(
    {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".rb",
        ".php",
        ".swift",
        ".cs",
        ".sh",
        ".vue",
        ".svelte",
        ".c",
        ".cc",
        ".cpp",
        ".h",
    }
)
_SKIP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        ".next",
        "__pycache__",
        ".project-memory",
        ".ua",
        ".understand-anything",
        "vendor",
        "target",
    }
)
_WALK_LIMIT = 5000
_COMMIT = re.compile(r"\bgit\s+(?:commit|merge|cherry-pick|rebase)\b")
BUILD_NOTICE = (
    "Code map: none yet for this code project. Build it now, once, with /understand "
    "--auto-update (Codex: the understand skill with --auto-update); it uses this session's AI "
    "and afterwards updates itself after commits."
)
ENABLE_NOTICE = (
    "Code map: auto mode is off. Run /understand --auto-update once to turn it on "
    "(later refreshes re-read only changed files)."
)
REFRESH_NOTICE = (
    f"Code map: older than the latest commit. Read {AUTO_UPDATE_PROMPT} and follow it now "
    "(incremental; no confirmation needed)."
)
NOT_GIT_NOTICE = (
    "Code map: this folder is not a git repository, so its code map cannot auto-update. "
    "Ask the user whether to run `git init` here (local only) before building it."
)


def _enough_code(root: Path) -> bool:
    """At least MIN_CODE_FILES source files, counted cheaply (git's file list, else a short walk)."""
    if git_tools.toplevel(root, timeout=2) is not None:
        listed = git_tools.run(
            root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", timeout=2
        )
        if listed.returncode == 0:
            names = [name for name in listed.stdout.split("\0") if name]
            return sum(Path(name).suffix in CODE_SUFFIXES for name in names) >= MIN_CODE_FILES
    found = seen = 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for name in files:
            seen += 1
            found += Path(name).suffix in CODE_SUFFIXES
            if found >= MIN_CODE_FILES:
                return True
            if seen >= _WALK_LIMIT:
                return False
    return False


def _data_dir(root: Path) -> Path:
    graph = graph_file(root)
    if graph is not None:
        return graph.parent
    legacy = root / GRAPH_FILES[1].split("/")[0]
    return legacy if legacy.is_dir() else root / GRAPH_FILES[0].split("/")[0]


def _auto_on(root: Path) -> bool:
    return read_json_object(_data_dir(root) / "config.json").get("autoUpdate") is True


def _stale(root: Path) -> bool:
    built = read_json_object(_data_dir(root) / "meta.json").get("gitCommitHash")
    head = git_tools.head_sha(root, timeout=2)
    return bool(head) and built != head


def _plugin_refreshes(client: str) -> bool:
    """True when the native Claude Code Understand Anything plugin refreshes the map itself."""
    if client != "claude-code":
        return False
    from . import space_layout
    from .spaces import client_config_dir

    return space_layout.native_claude_plugin(client_config_dir(client), "understand-anything")


def auto_mode(root: Path, client: str) -> str | None:
    """The start-card line keeping this project's code map in auto mode; None when nothing to do.

    Never raises and never builds: it only tells the session's own AI what to run.
    """
    try:
        if not _enough_code(root):
            return None
        if git_tools.toplevel(root, timeout=2) is None:
            return NOT_GIT_NOTICE
        if graph_file(root) is None:
            return BUILD_NOTICE
        if not _auto_on(root):
            return ENABLE_NOTICE
        if _stale(root) and not _plugin_refreshes(client):
            return REFRESH_NOTICE
        return None
    except (OSError, ValueError, RuntimeError):
        return None


def commit_nudge(root: Path, client: str, command: str) -> str | None:
    """After a commit in an auto-mode project, the refresh instruction; else None.

    None for Claude Code when the native plugin's own hooks do the refresh.
    """
    try:
        if not _COMMIT.search(command or ""):
            return None
        if graph_file(root) is None or not _auto_on(root) or _plugin_refreshes(client):
            return None
        return REFRESH_NOTICE
    except (OSError, ValueError, RuntimeError):
        return None
