"""Environment health checks for `project-context doctor`, the LaunchAgent and the start card.

Checks only read state. None of them trusts Codex hooks, re-enables the LaunchAgent, rebuilds
a code graph or edits configuration; each failure names the command that fixes it. Facts about
the installation come from the installer journal, never from copies of installer constants.

Client configuration files can hold API keys and tokens, so a result's `detail` and `fix` carry
only names, paths and booleans, never a configuration value; `run` also passes both through
`redact_secrets` as a final safeguard. SessionStart calls `is_stale`, `run(network=False)` and
`write_status`, and the session card calls `failures_for_card`, on every session start.
"""

import contextlib
import contextvars
import errno
import json
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any, TypeVar

from .ingest import redact_secrets
from .models import read_json, read_json_object
from .space_layout import CLIENT_HOMES

JOURNAL_NAME = ".project-context-install.json"
STATUS_NAME = "health.json"
STATUS_VERSION = 1
SKIPPED = "skipped (network off)"
DEADLINE_SKIPPED = "skipped (time limit reached)"
# run()'s default time limit, under SessionStart's 3 s HEALTH_CHECK_SECONDS bound.
DEFAULT_DEADLINE_SECONDS = 2.0
NOT_INSTALLED = "not installed by this tool"
CARD_LIMIT = 5
CARD_LINE_CHARS = 200
COMMAND_TIMEOUT = 5.0
MCP_TIMEOUT = 15.0
CODE_GRAPH_STALE_FILES = 25
CODE_GRAPH_HEAD_BYTES = 65536
EXTRACTION_BACKLOG_LIMIT = 500
# launch_agent fails when the last full (network) health run is older than this.
LAUNCH_AGENT_MAX_AGE_HOURS = 48
# The only file name a journal's `installer` may point at.
INSTALLER_NAME = "install-environment.py"
# A checksums card line is `checksums: <detail> (fix: <CHECKSUM_FIX>)`; both bounds keep it under
# CARD_LINE_CHARS so the fix is never cut off. Longer detail is summarized; the doctor lists all.
CHECKSUM_DETAIL_CHARS = 90
CHECKSUM_FIX = "project-context doctor --check checksums lists them; ./setup.sh re-links"
# launch_agent's detail for an agent the user turned off; daily_run_overdue reads it back.
LAUNCH_AGENT_DISABLED = "turned off in System Settings by you; daily health runs are paused"
_LAUNCH_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
NESTED_MARKER_DEPTH = 4
# The nested-marker walk stops after this many folders per space: SessionStart runs it.
NESTED_MARKER_MAX_DIRS = 2000
SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__", ".project-memory"})
# A saved check time this far in the future (clock change, bad edit) counts as stale.
FUTURE_TOLERANCE = timedelta(minutes=5)
CODEX_TRUST_FIX = (
    "Start Codex and approve the project-context hooks in its hook review prompt; "
    "the installer never writes trust."
)
MCP_INITIALIZE = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "project-context-doctor", "version": "1"},
        },
    }
)
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str
    fix: str = ""
    # A check run(network=False) did not run: neither passed nor failed (ok stays False).
    skipped: bool = False
    # Doctor-only specifics (e.g. `class: ~/path`), redacted by run. write_status never saves
    # them, so they never reach health.json or the session card.
    paths: list[str] = field(default_factory=list)


def status_path() -> Path:
    """~/.project-context/health.json, computed without creating anything."""
    from .spaces import state_path  # P2: the one owner of the ~/.project-context location

    return state_path() / STATUS_NAME


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _journal() -> dict[str, Any]:
    return read_json_object(Path.home() / JOURNAL_NAME, "utf-8")


def _owner(journal: dict[str, Any]) -> str:
    owner = journal.get("owner")
    return owner if isinstance(owner, str) else ""


def _hook_entries(journal: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The journal's hook registrations for known clients; malformed entries are left out."""
    hooks = journal.get("hooks")
    if not isinstance(hooks, dict):
        return {}
    return {
        client: entry
        for client, entry in hooks.items()
        if client in CLIENT_HOMES
        and isinstance(entry, dict)
        and isinstance(entry.get("command"), str)
        and isinstance(entry.get("events"), list)
    }


def _config_dir(client: str) -> Path:
    from .spaces import client_config_dir

    return client_config_dir(client)


def _hook_config(client: str, entry: dict[str, Any] | None = None) -> Path:
    """The hook file the installer recorded, else the active client folder's default file."""
    recorded = (entry or {}).get("config")
    if isinstance(recorded, str) and recorded:
        return Path(recorded)
    return _config_dir(client) / ("settings.json" if client == "claude-code" else "hooks.json")


def _owned_handlers(config: Path, owner: str) -> Iterator[tuple[str, int, int, dict[str, Any]]]:
    """(event, group index, handler index, handler) for every handler the installer owns."""
    if not owner:
        return
    hooks = read_json_object(config, "utf-8").get("hooks")
    if not isinstance(hooks, dict):
        return
    for event, groups in hooks.items():
        for group_index, group in enumerate(groups if isinstance(groups, list) else []):
            handlers = group.get("hooks", []) if isinstance(group, dict) else []
            for handler_index, handler in enumerate(handlers if isinstance(handlers, list) else []):
                if isinstance(handler, dict) and handler.get("statusMessage") == owner:
                    yield str(event), group_index, handler_index, handler


def _run(
    command: list[str], timeout: float = COMMAND_TIMEOUT, stdin: str | None = None
) -> subprocess.CompletedProcess[str] | None:
    """Run a command with its output captured and a timeout; None when it fails to finish.

    Output is always captured and stdin is the given text or /dev/null, so a child (or one it
    leaves behind) never holds the hook's own pipes; on timeout the child is killed.
    """
    try:
        if stdin is None:
            return subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        return subprocess.run(
            command, input=stdin, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _names(items: list[str], limit: int = 5) -> str:
    shown = ", ".join(items[:limit])
    return shown + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


def _snake(event: str) -> str:
    """Codex trust keys use snake_case event names: PostToolUse -> post_tool_use."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", event).lower()


def _program(command: str) -> list[str] | None:
    """argv of a hook command without leading `NAME=value` assignments; None if unparsable."""
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    while argv and _ENV_ASSIGNMENT.match(argv[0]):
        argv.pop(0)
    return argv


def _runtime(journal: dict[str, Any]) -> str | None:
    for entry in _hook_entries(journal).values():
        argv = _program(entry["command"])
        if argv:
            return argv[0]
    return None


def _mcp_initialize(command: str) -> bool:
    """True when `<runtime> mcp` answers a JSON-RPC initialize request on stdio."""
    result = _run([command, "mcp"], timeout=MCP_TIMEOUT, stdin=MCP_INITIALIZE + "\n")
    if result is None:
        return False
    for line in result.stdout.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("id") == 1 and "result" in message:
            return True
    return False


def check_hooks_registered() -> CheckResult:
    name = "hooks_registered"
    journal = _journal()
    owner, entries = _owner(journal), _hook_entries(journal)
    if not owner or not entries:
        return CheckResult(
            name, False, f"hooks {NOT_INSTALLED} (no hook registrations recorded)", "./setup.sh"
        )
    missing = []
    for client, entry in sorted(entries.items()):
        present = {
            event
            for event, _, _, handler in _owned_handlers(_hook_config(client, entry), owner)
            if handler.get("command") == entry["command"]
        }
        missing += [f"{client}:{event}" for event in entry["events"] if event not in present]
    if missing:
        return CheckResult(name, False, "missing: " + _names(missing), "./setup.sh")
    return CheckResult(name, True, "registered for " + ", ".join(sorted(entries)))


def check_codex_hook_trust() -> CheckResult:
    """Detect, never write, Codex trust entries for the owned handlers."""
    name = "codex_hook_trust"
    journal = _journal()
    entry = _hook_entries(journal).get("codex")
    if entry is None:
        return CheckResult(name, True, f"Codex hooks {NOT_INSTALLED}")
    hooks_path = _hook_config("codex", entry)
    try:
        # Codex keeps trust beside the hooks.json it trusts, wherever CODEX_HOME points now.
        config = tomllib.loads((hooks_path.parent / "config.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        config = {}
    hooks_table = config.get("hooks")
    state = hooks_table.get("state") if isinstance(hooks_table, dict) else None
    if not isinstance(state, dict):
        return CheckResult(
            name, True, "unknown: no Codex hook trust state found locally", CODEX_TRUST_FIX
        )
    prefixes = {str(hooks_path), str(hooks_path.resolve())}
    untrusted = []
    for event, group, handler, _ in _owned_handlers(hooks_path, _owner(journal)):
        suffix = f":{_snake(event)}:{group}:{handler}"
        trusted = (state.get(prefix + suffix) for prefix in prefixes)
        if not any(
            isinstance(found, dict) and str(found.get("trusted_hash", "")).startswith("sha256:")
            for found in trusted
        ):
            untrusted.append(f"{event}[{group}]")
    if untrusted:
        return CheckResult(name, False, "not trusted: " + _names(untrusted), CODEX_TRUST_FIX)
    return CheckResult(
        name, True, "trust recorded for every owned hook (hash freshness cannot be verified)"
    )


def check_hook_commands_executable() -> CheckResult:
    """Every owned hook command's program exists and is executable.

    A failure names the program path (or the hook's client and event), never the command text:
    a command can carry `NAME=value` assignments.
    """
    name = "hook_commands_executable"
    journal = _journal()
    owner, entries = _owner(journal), _hook_entries(journal)
    if not owner or not entries:
        return CheckResult(name, False, f"hook commands {NOT_INSTALLED}", "./setup.sh")
    seen: set[str] = set()
    broken: list[str] = []
    for client, entry in sorted(entries.items()):
        for event, _, _, handler in _owned_handlers(_hook_config(client, entry), owner):
            command = handler.get("command")
            if not isinstance(command, str) or command in seen:
                continue
            seen.add(command)
            argv = _program(command)
            if argv is None:
                broken.append(f"{client}:{event} (unparsable command)")
            elif not argv:
                broken.append(f"{client}:{event} (empty command)")
            elif argv[0] == "bash":
                if len(argv) < 2 or not Path(argv[1]).is_file():
                    broken.append(argv[1] if len(argv) > 1 else f"{client}:{event} (bash)")
            elif not (os.access(argv[0], os.X_OK) or shutil.which(argv[0])):
                broken.append(argv[0])
    if not seen:
        return CheckResult(name, False, "no owned hook commands found", "./setup.sh")
    if broken:
        return CheckResult(
            name, False, "not executable: " + _names(broken), "./setup.sh (reinstalls the runtime)"
        )
    return CheckResult(name, True, f"{len(seen)} hook command(s) executable")


def _registered_mcp(journal: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    mcp = journal.get("mcp")
    for client, servers in sorted((mcp if isinstance(mcp, dict) else {}).items()):
        if not isinstance(servers, dict):
            continue
        for server, entry in sorted(servers.items()):
            if isinstance(entry, dict):
                yield str(client), str(server), entry


def check_mcp_reachable() -> CheckResult:
    """The project-context MCP server answers, and every registered stdio command exists.

    A failure names the client and server, never the registered command, arguments or env.
    """
    name = "mcp_reachable"
    journal = _journal()
    problems = []
    for client, server, entry in _registered_mcp(journal):
        command = entry.get("command")
        if not isinstance(command, str) or not command:
            if entry.get("url"):
                continue  # a remote server: nothing local to find
            problems.append(f"{client}:{server} (no command)")
        elif not (shutil.which(command) or os.access(command, os.X_OK)):
            problems.append(f"{client}:{server} (command not found)")
    runtime = _runtime(journal)
    if runtime is None:
        problems.append(f"project-context runtime {NOT_INSTALLED}")
    elif not _mcp_initialize(runtime):
        problems.append("project-context MCP server did not answer initialize")
    if problems:
        return CheckResult(name, False, _names(problems), "./setup.sh, then restart the client")
    return CheckResult(name, True, "project-context MCP server answers; registered commands found")


# --- Project and space checks ------------------------------------------------------------------
# These run across every registered project and every space, while the result reaches a session
# card in one space. Walls apply both ways, so a detail or fix carries counts only: never a
# project name, path, space id or record content. Project stores are opened read-only, without
# sidecar files and only at the current schema: a check never creates, migrates or writes one.

_T = TypeVar("_T")
STORE_MISSING = "missing stores"
STORE_OLDER = "stores at an older schema version"
STORE_NEWER = "stores at a newer schema version"
STORE_UNREADABLE = "unreadable stores"
STORE_BUSY = "busy stores"
# Store states that fail memory_map_freshness; the others (an older store, upgraded by its next
# normal use, and a store written to during both reads) are notes that never reach the card.
FAILING_STORE_STATES = frozenset({STORE_MISSING, STORE_NEWER, STORE_UNREADABLE})


@dataclass
class _RunState:
    """Per-run state: the deadline and one registry snapshot shared by every check."""

    deadline: float | None
    registry: Path | None = None
    roots: dict[str, Path] | None = None
    # Installer path -> loaded module, or (why it was not loaded, the fix for that reason).
    installers: dict[str, ModuleType | tuple[str, str]] = field(default_factory=dict)
    # Network on, no deadline and every network check selected: this run is itself a full run,
    # so it refreshes network_checked_at and must not judge the gap before it.
    full_run: bool = False


_RUN: contextvars.ContextVar[_RunState | None] = contextvars.ContextVar("health_run", default=None)


class _DeadlineReached(Exception):
    """The run's deadline passed inside a check: the check is reported as skipped."""


def _check_deadline() -> None:
    state = _RUN.get()
    if state is not None and state.deadline is not None and time.monotonic() >= state.deadline:
        raise _DeadlineReached


def _registered_roots() -> dict[str, Path]:
    """Project id -> root for registered projects whose root still exists (all spaces).

    Read once per run: every check of the run shares the snapshot."""
    from .engine import Engine

    state = _RUN.get()
    if state is not None and state.roots is not None:
        return dict(state.roots)
    roots = {}
    for project in Engine(state.registry if state is not None else None).projects():
        root = Path(project["root"])
        if root.is_dir():
            roots[str(project["project_id"])] = root
    if state is not None:
        state.roots = dict(roots)
    return roots


def _stores() -> Any:
    from .storage import ReadOnlyStores

    return ReadOnlyStores(_registered_roots(), current_only=True, no_sidecars=True)


def _read_once(
    stores: Any, project_id: str, read: Callable[[Any, str], _T]
) -> tuple[_T | None, Exception | None, bool]:
    """(value, error, changed): `changed` when a write landed during the read.

    A store read while no -wal file exists is opened immutable, so a concurrent write and
    checkpoint can tear the read; the fingerprint taken before and after detects that."""
    from . import storage

    root = stores.project_root(project_id)
    before = storage.store_fingerprint(root)
    value: _T | None = None
    error: Exception | None = None
    try:
        value = read(stores, project_id)
    except _DeadlineReached:
        raise
    except Exception as exc:  # noqa: BLE001 - one bad store must not abort the whole check
        error = exc
    return value, error, before != storage.store_fingerprint(root)


def _store_state(error: Exception) -> str:
    from .storage import SCHEMA_VERSION, StoreMissingError, StoreVersionError

    if isinstance(error, StoreMissingError):
        return STORE_MISSING
    if isinstance(error, StoreVersionError):
        return STORE_OLDER if error.version < SCHEMA_VERSION else STORE_NEWER
    return STORE_UNREADABLE


def _read_stores(read: Callable[[Any, str], _T]) -> tuple[list[_T], dict[str, int]]:
    """`read(stores, project_id)` for every registered store, and counts of stores not read.

    `stores` has the engine-shaped `connect(project_id)`/`project_root`, read-only. A read
    that raised or overlapped a write is retried once; a store still changing is `busy`."""
    stores = _stores()
    values: list[_T] = []
    problems: dict[str, int] = {}
    for project_id in stores.roots:
        _check_deadline()
        value, error, changed = _read_once(stores, project_id, read)
        if error is not None or changed:
            value, error, changed = _read_once(stores, project_id, read)
        if changed:
            state = STORE_BUSY
        elif error is not None:
            state = _store_state(error)
        else:
            values.append(value)  # type: ignore[arg-type]  # read returned without error
            continue
        problems[state] = problems.get(state, 0) + 1
    return values, problems


def _problem_text(problems: dict[str, int]) -> str:
    return "; ".join(f"{kind}: {count}" for kind, count in sorted(problems.items()))


def _unread_note(problems: dict[str, int]) -> str:
    """Suffix naming, per state, the stores a check skipped (busy, older, unreadable...)."""
    return f"; not checked: {_problem_text(problems)}" if problems else ""


def _map_state(stores: Any, project_id: str) -> tuple[bool, bool]:
    """(stale, graph unusable): the graph is unusable when it cannot be parsed or has no
    provenance revision, which get_project_status reports as graph_error."""
    from .engine import context_graph_state, projection_state

    with stores.connect(project_id) as db:
        state = projection_state(db)
    graph = context_graph_state(stores.project_root(project_id), state["revision"], bounded=True)
    graph_stale = graph["graph_revision"] is not None and graph["graph_stale"]
    return bool(state["projection_stale"] or graph_stale), "graph_error" in graph


def check_memory_map_freshness() -> CheckResult:
    name = "memory_map_freshness"
    states, problems = _read_stores(_map_state)
    count = sum(stale for stale, _ in states)
    unusable = sum(error for _, error in states)
    parts = [f"stale context map in {count} project(s)"] if count else []
    note = f"unusable context graph in {unusable} project(s)" if unusable else ""
    detail = "; ".join(part for part in (*parts, _problem_text(problems), note) if part)
    failing = FAILING_STORE_STATES & set(problems)
    if not count and not failing:
        return CheckResult(name, True, "context maps current" + (f"; {detail}" if detail else ""))
    fixes = []
    if count:
        fixes.append("project-context publish <project-id> (then graph <project-id>)")
    if STORE_MISSING in failing:
        fixes.append("a missing store is created again by the project's next normal use")
    if STORE_NEWER in failing:
        fixes.append("Update project-context: a newer release wrote that store")
    if STORE_UNREADABLE in failing:
        fixes.append("run project-context doctor in that project")
    return CheckResult(name, False, detail, "; ".join(fixes))


def _code_graph_commit(root: Path) -> tuple[Path, str | None] | None:
    """The code graph file and its recorded commit, or None when the project has no graph."""
    from .code_graph import graph_file

    graph = graph_file(root)
    if graph is None:
        return None
    try:
        with graph.open("rb") as handle:
            head = handle.read(CODE_GRAPH_HEAD_BYTES).decode("utf-8", "replace")
    except OSError:
        return graph, None
    match = re.search(r'"gitCommitHash"\s*:\s*"([0-9a-fA-F]{7,40})"', head)
    return graph, match.group(1) if match else None


def _changed_since(root: Path, commit: str) -> int | None:
    """Files changed between the graph's commit and HEAD; no diff when the graph is at HEAD."""
    from . import git_tools

    try:
        head = git_tools.head_sha(root, timeout=COMMAND_TIMEOUT)
        if head and head.lower().startswith(commit.lower()):
            return 0
        result = git_tools.run(
            root, "diff", "--name-only", "--no-renames", commit, "HEAD", timeout=COMMAND_TIMEOUT
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode:
        return None
    return len([line for line in result.stdout.splitlines() if line.strip()])


def check_code_graph_freshness() -> CheckResult:
    name = "code_graph_freshness"
    stale = unknown = current = 0
    for root in _registered_roots().values():
        _check_deadline()
        found = _code_graph_commit(root)
        if found is None:
            continue
        commit = found[1]
        changed = _changed_since(root, commit) if commit else None
        if changed is None:
            unknown += 1
        elif changed >= CODE_GRAPH_STALE_FILES:
            stale += 1
        else:
            current += 1
    if stale or unknown:
        parts = [f"stale code graph in {stale} project(s)"] if stale else []
        if unknown:
            parts.append(f"graph commit unknown in {unknown} project(s)")
        return CheckResult(
            name,
            False,
            "; ".join(parts),
            "Run /understand (Claude Code) or $understand (Codex) in that project; "
            "it is never rebuilt automatically",
        )
    return CheckResult(name, True, "code graphs current" if current else "no code graphs")


def check_rule_budget() -> CheckResult:
    from . import rules_budget

    name = "rule_budget"
    paths = rules_budget.default_paths()  # the one owner of the always-loaded rules location
    rules = rules_budget.files(paths)
    if not rules:
        return CheckResult(name, True, "no always-loaded rules installed")
    total = rules_budget.measure(paths)
    state = rules_budget.status(total)
    detail = (
        f"{total} bytes in {len(rules)} rule files ({state}; "
        f"warn {rules_budget.WARN_BYTES}, fail {rules_budget.FAIL_BYTES})"
    )
    fix = "" if state == "ok" else "Move how-to detail from home/rules into on-demand skills"
    return CheckResult(name, state != "fail", detail, fix)


def check_quarantined_secrets() -> CheckResult:
    """Counts only: a quarantined chunk's content or locator could hold the secret."""
    from . import ingest

    name = "quarantined_secrets"
    counts, problems = _read_stores(ingest.quarantine_count)
    found = [count for count in counts if count]
    if found:
        return CheckResult(
            name,
            False,
            f"{sum(found)} quarantined chunk(s) in {len(found)} project(s)"
            + _unread_note(problems),
            "Rotate the exposed credential; quarantined chunks are never indexed. "
            "Remove their source with project-context forget",
        )
    return CheckResult(name, True, "no quarantined chunks" + _unread_note(problems))


def _company_spaces() -> list[Any]:
    from .spaces import list_spaces

    return [space for space in list_spaces() if space.kind == "company"]


def _nested_markers(root: Path) -> int:
    """`.company` markers below a space root, at most NESTED_MARKER_DEPTH folders down."""
    from .space_layout import MARKER

    found = 0
    for visited, (base, dirs, files) in enumerate(os.walk(root), start=1):
        depth = len(Path(base).relative_to(root).parts)
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and depth < NESTED_MARKER_DEPTH]
        if depth and MARKER in files:
            found += 1
        if visited >= NESTED_MARKER_MAX_DIRS:
            break
    return found


def check_wall_settings() -> CheckResult:
    from .spaces import work_root

    name = "wall_settings"
    if not work_root().is_dir():
        return CheckResult(
            name, True, "no work root yet; everything is personal and walls are inactive"
        )
    spaces = _company_spaces()
    claude = codex = nested = 0
    missing: set[int] = set()
    for index, space in enumerate(spaces):
        permissions = read_json_object(space.root / ".claude/settings.json").get("permissions")
        blocked = isinstance(permissions, dict) and all(
            permissions.get(key) is True
            for key in (
                "blockReadsOutsideWorkingDirectories",
                "blockWritesOutsideWorkingDirectories",
            )
        )
        if not blocked:
            claude += 1
            missing.add(index)
        if not (space.root / ".codex/config.toml").is_file():
            codex += 1
            missing.add(index)
        nested += _nested_markers(space.root)
    if missing:
        return CheckResult(
            name,
            False,
            f"{len(missing)} company space(s) missing wall settings "
            f"(Claude settings: {claude}, Codex config: {codex})",
            "./setup.sh (regenerates installer-owned space settings)",
        )
    stale, uncovered, fallback = _stale_walls()
    if stale:
        return CheckResult(
            name,
            False,
            f"walls stale: {stale} company space(s) leave {uncovered} personal location(s) or "
            "other space(s) out of their deny rules (a repo or folder appeared after the walls "
            "were written)",
            "project-context space refresh (or ./setup.sh) regenerates every company's walls",
        )
    detail = "company spaces walled" if spaces else "no company spaces"
    if nested:
        detail += "; nested .company markers found (nearest wins)"
    if fallback:
        detail += (
            f"; {fallback} company space(s) use Codex's workspace-write fallback, which cannot "
            "deny reads of personal repos (only the hook wall guard stops them there)"
        )
    return CheckResult(name, True, detail)


def _stale_walls() -> tuple[int, int, int]:
    """(company spaces with stale walls, distinct paths they leave out, spaces on the Codex
    fallback).

    The expected walls come from space_layout.wall_inputs, the installer's own source: each
    company's Claude deny list must hold the Read rule of every other space, walled folder
    and personal location, and a Codex cabinet with a permission profile its deny line. A
    Codex cabinet without a profile is on the workspace-write fallback (counted, never stale).
    Counts only: no path is named.
    """
    from . import space_layout
    from .identity import default_registry_dir
    from .spaces import work_root

    registry = default_registry_dir() / space_layout.REGISTRY_NAME
    found = space_layout.wall_inputs(work_root(), registry, Path.home())
    stale = fallback = 0
    uncovered: set[str] = set()
    home = Path.home()
    for space in found.spaces:
        if space["kind"] != "company":
            continue
        root = Path(space["root"])
        permissions = read_json_object(root / ".claude/settings.json").get("permissions")
        deny = permissions.get("deny") if isinstance(permissions, dict) else None
        have = set(deny) if isinstance(deny, list) else set()
        cabinet = space_layout.cabinet("codex", home, space["id"]) / "config.toml"
        try:
            text = cabinet.read_text() if cabinet.is_file() else ""
        except (OSError, ValueError):
            text = ""
        header = "[permissions." + space_layout.codex_profile_name(space["id"]) + ".filesystem]"
        profile = header in text
        fallback += bool(text and not profile and found.personal)
        roots = space_layout.other_roots(space, found.spaces, found.walled, found.personal)
        missing = [
            root
            for root in roots
            if space_layout.claude_read_rule(root) not in have
            or (profile and space_layout.codex_deny_line(root) not in text)
        ]
        if missing:
            stale += 1
            uncovered.update(missing)
    return stale, len(uncovered), fallback


def check_cabinets() -> CheckResult:
    from .spaces import cabinet_dirs

    name = "cabinets"
    spaces = _company_spaces()
    if not spaces:
        return CheckResult(name, True, "no company spaces")
    problems = [] if shutil.which("direnv") else ["direnv not installed"]
    envrc_missing = cabinets_missing = 0
    for space in spaces:
        envrc = space.root / ".envrc"
        try:
            text = envrc.read_text() if envrc.is_file() else ""
        except (OSError, ValueError):
            text = ""
        if "CLAUDE_CONFIG_DIR" not in text or "CODEX_HOME" not in text:
            envrc_missing += 1
        cabinets_missing += sum(not cabinet.is_dir() for cabinet in cabinet_dirs(space).values())
    if envrc_missing:
        problems.append(f"{envrc_missing} company space(s) without the .envrc exports")
    if cabinets_missing:
        problems.append(f"{cabinets_missing} missing cabinet folder(s)")
    if problems:
        return CheckResult(
            name,
            False,
            "; ".join(problems),
            "brew install direnv, run `direnv allow` in each company folder; "
            "./setup.sh seeds missing cabinets",
        )
    return CheckResult(name, True, "cabinets ready")


# The legacy-folder check stops counting after this many entries (it runs at SessionStart).
LEGACY_SCAN_LIMIT = 1000


def _legacy_file_count(folder: Path) -> int:
    """Files in the old layout's people/ and notes/ folders, at most LEGACY_SCAN_LIMIT seen."""
    from .space_layout import SUBDIRS

    found = seen = 0
    for sub in dict.fromkeys(part.split("/")[0] for part in SUBDIRS):
        for _base, dirs, files in os.walk(folder / sub):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            found += len(files)
            seen += len(dirs) + len(files)
            if seen >= LEGACY_SCAN_LIMIT:
                return found
    return found


def check_legacy_personal() -> CheckResult:
    """Advice, never a failure: an old `Personal` folder (of the work root or ~/Work) whose
    people/ or notes/ still hold files. Personal notes and people now live in each repo
    (ADR 0015); nothing is moved. One result, however many folders or files."""
    from .space_layout import PERSONAL_FOLDER
    from .spaces import work_root

    name = "legacy_personal"
    candidates = dict.fromkeys(
        (work_root() / PERSONAL_FOLDER, Path.home() / "Work" / PERSONAL_FOLDER)
    )
    found = [(folder, _legacy_file_count(folder)) for folder in candidates if folder.is_dir()]
    found = [(folder, count) for folder, count in found if count]
    if not found:
        return CheckResult(name, True, "no old personal notes folder with files")
    listed = "; ".join(
        f"{_display_path(str(folder))} holds {count} file(s)" for folder, count in found
    )
    return CheckResult(
        name,
        True,
        "old personal folder: " + listed + ". Personal people files and notes now live in "
        "each personal repo's .project-memory/ (people/, notes/, notes/daily/)",
        "Move what you still need into the matching repo's .project-memory/ yourself; "
        "nothing is moved for you, and the old folder stays walled from company sessions",
    )


def check_company_personal_notes() -> CheckResult:
    """Personal people files or notes inside a company folder (review 9, I2; ADR 0015).

    Looks at each company's direct child folders and its registered repos: a repo whose
    `.project-memory/people` or `notes` hold files carries personal notes every session of
    that company can read. Counts only, never a path; the fix names the move command.
    """
    from . import space_layout
    from .identity import default_registry_dir
    from .spaces import NOTES_MOVED_FOLDER, personal_note_files

    name = "company_personal_notes"
    companies = _company_spaces()
    if not companies:
        return CheckResult(name, True, "no company spaces")
    registered = space_layout.registered_roots(default_registry_dir() / space_layout.REGISTRY_NAME)
    repos = files = 0
    for space in companies:
        try:
            children = [child for child in space.root.iterdir() if child.is_dir()]
        except OSError:
            children = []
        inside = [Path(root) for root in registered if space.root in Path(root).parents]
        for repo in dict.fromkeys(children + inside):
            count = personal_note_files(repo)[1]
            if count:
                repos += 1
                files += count
    if not repos:
        return CheckResult(name, True, "no personal notes inside company folders")
    return CheckResult(
        name,
        False,
        f"{repos} repo(s) inside company folders hold {files} personal people or note "
        "file(s) in .project-memory/people or notes, readable by that company's sessions",
        f"Move each repo's .project-memory/people and notes to ~/{NOTES_MOVED_FOLDER}/"
        "<repo>-<time>/ (outside the work root); `project-context register <repo>` prints "
        "the exact command",
    )


def _pending_chunks(engine: Any, project_id: str) -> int:
    """Read-only count; `extraction_status` would also sync (write) the queue."""
    with engine.connect(project_id) as db:
        try:
            row = db.execute(
                "SELECT COUNT(*) FROM extraction_chunks WHERE state='pending'"
            ).fetchone()
        except sqlite3.OperationalError:
            return 0
    return int(row[0])


def check_extraction_backlog() -> CheckResult:
    name = "extraction_backlog"
    pending, problems = _read_stores(_pending_chunks)
    large = [count for count in pending if count > EXTRACTION_BACKLOG_LIMIT]
    if large:
        return CheckResult(
            name,
            False,
            f"extraction backlog over {EXTRACTION_BACKLOG_LIMIT} chunks in {len(large)} "
            "project(s)" + _unread_note(problems),
            "It drains about 8 chunks per active turn; see project-context extraction-status",
        )
    return CheckResult(
        name,
        True,
        f"backlog under {EXTRACTION_BACKLOG_LIMIT} chunks per project" + _unread_note(problems),
    )


def _records_index_matches(stores: Any, project_id: str) -> bool:
    """No record missing from records_fts and no records_fts row without a record."""
    from .storage import records_fts_in_step

    with stores.connect(project_id) as db:
        return records_fts_in_step(db)


def check_records_index() -> CheckResult:
    """records_fts against records by record_id, both ways. FTS5's 'integrity-check' is an
    INSERT, which a read-only connection refuses; `doctor PROJECT --repair` rebuilds one index."""
    name = "records_index"
    matches, problems = _read_stores(_records_index_matches)
    broken = matches.count(False)
    if broken:
        return CheckResult(
            name,
            False,
            f"records_fts out of step with records in {broken} project(s)" + _unread_note(problems),
            "project-context doctor PROJECT_ID --repair (rebuilds that project's index)",
        )
    return CheckResult(name, True, "records_fts in step with records" + _unread_note(problems))


def check_container_roots() -> CheckResult:
    """No registered root is a container of projects (identity.container_reason, ADR 0014):
    such a project's chats mix unrelated work. Retiring it is the user's call."""
    from .identity import container_reason

    name = "container_roots"
    roots = _registered_roots()
    flagged = []
    for project_id, root in roots.items():
        _check_deadline()
        if container_reason(root, roots.values()):
            flagged.append(project_id)
    if not flagged:
        return CheckResult(name, True, "no registered container folders")
    from .models import ANY_SPACE_FLAG

    more = f" (and the other {len(flagged) - 1} listed by doctor)" if len(flagged) > 1 else ""
    # The flag lets the command reach a project of another space from whatever terminal the
    # user runs it in (without it, retire sees only the current folder's space).
    return CheckResult(
        name,
        False,
        f"container folder registered as {len(flagged)} project(s)",
        f"project-context retire {flagged[0]} {ANY_SPACE_FLAG} previews{more}; the user adds --yes",
        paths=[f"{project_id}: {_display_path(str(roots[project_id]))}" for project_id in flagged],
    )


# --- Installer-backed checks --------------------------------------------------------------------
# checksums and launch_agent take their semantics (drift classes, launchctl state) from the
# installer the journal records, never from copies. That path comes from a user file and is then
# executed, so it is validated first; the source is compiled in memory (no __pycache__ write) and
# running it only defines names (its `main` is guarded). Details carry counts and classes; the
# paths of the user's own files appear only in `paths`, which only the doctor prints.


SETUP_RECORDS_INSTALLER = "./setup.sh (records the installer again)"
INSTALLER_BROKEN_FIX = "repair the installer file (git status in its checkout shows the change)"


class InstallerRefused(Exception):
    """The journal's installer failed validation; the message says why, never the path.

    `fix` is the step that actually resolves that reason."""

    def __init__(self, reason: str, fix: str = SETUP_RECORDS_INSTALLER) -> None:
        super().__init__(reason)
        self.fix = fix


def _shell_path(path: Path) -> str:
    """A path for a fix command: ~/... under HOME (so the tilde still expands), else quoted."""
    shown = _display_path(str(path))
    return "~/" + shlex.quote(shown[2:]) if shown.startswith("~/") else shlex.quote(shown)


def _read_installer(path: Path) -> bytes:
    """The installer's bytes, read through one descriptor that passed every validation."""
    if not path.is_absolute():
        raise InstallerRefused("path is relative")
    if path.name != INSTALLER_NAME:
        raise InstallerRefused(f"file name is not {INSTALLER_NAME}")
    try:
        # O_NOFOLLOW refuses a symlink; O_NONBLOCK keeps a FIFO from blocking the open.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise InstallerRefused("it is a symlink") from None
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            raise InstallerRefused("file missing") from None
        if exc.errno == errno.EISDIR:
            raise InstallerRefused("not a regular file") from None
        raise InstallerRefused(
            f"unreadable ({type(exc).__name__})", "check the installer file's permissions"
        ) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise InstallerRefused("not a regular file")
        if info.st_uid != os.getuid():
            raise InstallerRefused(
                "not owned by you",
                "the installer belongs to another user: check who changed it and restore "
                "your own checkout before trusting it",
            )
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise InstallerRefused("group- or world-writable", f"chmod go-w {_shell_path(path)}")
        with os.fdopen(os.dup(fd), "rb") as handle:
            return handle.read()
    finally:
        os.close(fd)


def _load_installer(path: Path) -> ModuleType:
    """The installer is the single source of manifest and launchctl semantics."""
    source = _read_installer(path)
    module = ModuleType("project_context_installer")  # not __main__: main() does not run
    module.__file__ = str(path)
    exec(compile(source, str(path), "exec", dont_inherit=True), module.__dict__)  # noqa: S102
    return module


def _installer(name: str, journal: dict[str, Any]) -> ModuleType | CheckResult:
    """journal["installer"], loaded at most once per run, or a failed result saying why.

    A load error is reported by exception type only: its message could carry file content."""
    raw = journal.get("installer")
    state = _RUN.get()
    cache: dict[str, ModuleType | tuple[str, str]] = state.installers if state is not None else {}
    key = raw if isinstance(raw, str) else ""
    if key not in cache:
        try:
            if not key:
                raise InstallerRefused("no installer recorded")
            cache[key] = _load_installer(Path(key))
        except InstallerRefused as exc:
            cache[key] = (str(exc), exc.fix)
        except (Exception, SystemExit) as exc:  # noqa: BLE001 - any installer error is a result
            # Re-running setup runs this same file, so it cannot repair it.
            cache[key] = (type(exc).__name__, INSTALLER_BROKEN_FIX)
    found = cache[key]
    if not isinstance(found, tuple):
        return found
    reason, fix = found
    return CheckResult(name, False, f"installer not loaded: {reason}", fix)


def _display_path(path: str) -> str:
    """A path under HOME shown as ~/...; run() redacts it as well."""
    home = str(Path.home()).rstrip("/")
    return "~" + path[len(home) :] if path == home or path.startswith(home + "/") else path


def _word(value: Any, fallback: str) -> str:
    """A journal-supplied group or exception name, kept only when it is a plain word."""
    text = str(value)
    return text if re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", text) else fallback


def check_checksums() -> CheckResult:
    name = "checksums"
    journal = _journal()
    errors = journal.get("manifest_error")
    errors = errors if isinstance(errors, dict) else {}
    manifest = journal.get("manifest")
    has_manifest = isinstance(manifest, dict) and bool(manifest)
    # An install journal of any age: an owner, or (before owner existed) links or mcp.
    installed = bool(_owner(journal)) or any(key in journal for key in ("links", "mcp"))
    if installed and not any(key in journal for key in ("installer", "manifest", "manifest_error")):
        # Installed before checksums existed: nothing to compare yet, not a failure.
        return CheckResult(name, True, "no checksums recorded yet; ./setup.sh records them")
    if not journal.get("installer") or not (has_manifest or errors):
        return CheckResult(name, False, f"checksum manifest {NOT_INSTALLED}", "./setup.sh")
    installer = _installer(name, journal)
    if isinstance(installer, CheckResult):
        return installer
    info = set(installer.INFO_DRIFT)
    counts: dict[str, int] = {}
    changed = 0
    paths = []
    for item in installer.manifest_drift(journal):
        kind = _word(item.get("drift"), "unknown")
        paths.append(f"{kind}: {_display_path(str(item.get('path', '')))}")
        if kind in info:
            changed += 1
        else:
            counts[kind] = counts.get(kind, 0) + 1
    failed_groups = [
        f"{_word(group, 'a group')} ({_word(kind, 'error')})"
        for group, kind in sorted(errors.items(), key=lambda pair: str(pair[0]))
    ]
    paths += [f"manifest not recorded: {group}" for group in failed_groups]
    problems = [f"{kind}: {count}" for kind, count in sorted(counts.items())]
    problems += [f"manifest not recorded for {group}" for group in failed_groups]
    note = f"; {changed} source(s) changed since install (informational)" if changed else ""
    if problems:
        detail = "drift: " + "; ".join(problems) + note
        if len(detail) > CHECKSUM_DETAIL_CHARS:
            # The card cuts lines at CARD_LINE_CHARS: keep the fix whole, the doctor has the rest.
            detail = f"drift: {sum(counts.values())} item(s) in {len(counts)} class(es)"
            if failed_groups:
                detail += f"; manifest not recorded for {len(failed_groups)} group(s)"
        return CheckResult(name, False, detail, CHECKSUM_FIX, paths=paths)
    return CheckResult(name, True, "owned items match the manifest" + note, paths=paths)


def _full_run_overdue(status: dict[str, Any], plist: Path | None) -> str:
    """Why the last full (network) health run is overdue, or "" when it is not.

    With no full run recorded yet, the plist's age stands in for the time since install."""
    limit = timedelta(hours=LAUNCH_AGENT_MAX_AGE_HOURS)
    last = _parse_time(status.get("network_checked_at"))
    if last is not None:
        if _now() - last <= limit:
            return ""
        return f"no full health run since {last.astimezone(UTC):%Y-%m-%d %H:%M} UTC"
    try:
        installed = datetime.fromtimestamp(plist.stat().st_mtime, UTC) if plist else None
    except OSError:
        return ""
    if installed is None or _now() - installed <= limit:
        return ""
    return "no full health run recorded"


def check_daily_run_overdue() -> CheckResult:
    """The daily LaunchAgent's full run happened within LAUNCH_AGENT_MAX_AGE_HOURS.

    Offline on purpose: judged from saved state only (no installer, no launchctl), so the
    SessionStart run reports an agent that stopped running even when doctor is never run. A
    full run skips the judgement: it is the full run, and the saved time predates it."""
    name = "daily_run_overdue"
    entry = _journal().get("launch_agent")
    if sys.platform != "darwin" or not isinstance(entry, dict):
        return CheckResult(name, True, "no daily health LaunchAgent to watch")
    state = _RUN.get()
    if state is not None and state.full_run:
        return CheckResult(name, True, "this run is the full health run")
    status = load_status() or {}
    agent = next(
        (
            item
            for item in status.get("checks", [])
            if isinstance(item, dict) and item.get("name") == "launch_agent"
        ),
        None,
    )
    if agent is not None and agent.get("detail") == LAUNCH_AGENT_DISABLED:
        return CheckResult(
            name, True, "daily health runs paused: the LaunchAgent is turned off in System Settings"
        )
    plist = entry.get("path")
    overdue = _full_run_overdue(status, Path(plist) if isinstance(plist, str) and plist else None)
    if not overdue:
        return CheckResult(name, True, "daily full health run current")
    label = entry.get("label")
    fix = "project-context doctor shows why"
    if isinstance(label, str) and _LAUNCH_LABEL.match(label):
        fix += f"; launchctl kickstart gui/{os.getuid()}/{label} runs it now"
    return CheckResult(name, False, overdue, fix)


def check_launch_agent() -> CheckResult:
    """The daily LaunchAgent is installed, loaded and running. A NETWORK_CHECKS member: it
    starts launchctl, which an offline (SessionStart) run must not do."""
    name = "launch_agent"
    if sys.platform != "darwin":
        return CheckResult(name, True, "not applicable (macOS only)")
    journal = _journal()
    entry = journal.get("launch_agent")
    if not isinstance(entry, dict) or not journal.get("installer"):
        return CheckResult(name, False, f"daily health LaunchAgent {NOT_INSTALLED}", "./setup.sh")
    label = entry.get("label")
    if not isinstance(label, str) or not _LAUNCH_LABEL.match(label):
        return CheckResult(name, False, "LaunchAgent label in the install journal is malformed")
    plist = entry.get("path")
    if not isinstance(plist, str) or not plist or not Path(plist).is_file():
        shown = _display_path(plist) if isinstance(plist, str) else "(not recorded)"
        return CheckResult(
            name, False, "LaunchAgent plist missing", "./setup.sh", paths=[f"missing: {shown}"]
        )
    installer = _installer(name, journal)
    if isinstance(installer, CheckResult):
        return installer
    if installer.launch_agent_disabled(label):
        # The user's choice: a note, never a failure.
        return CheckResult(
            name,
            True,
            LAUNCH_AGENT_DISABLED,
            "To resume them, turn it back on in System Settings > General > "
            "Login Items & Extensions; the installer never re-enables it",
        )
    state = installer.launch_agent_state(label)
    if state == "not-loaded":
        return CheckResult(name, False, "not loaded", "./setup.sh (loads it again)")
    if state != "loaded":
        return CheckResult(name, True, "load state unknown (launchctl gave no answer)")
    # No staleness judgement here: this check runs only in full runs, so the saved full-run
    # time describes the gap before this run. daily_run_overdue judges it offline.
    return CheckResult(name, True, f"{label} loaded")


CHECKS: dict[str, Callable[[], CheckResult]] = {
    "hooks_registered": check_hooks_registered,
    "codex_hook_trust": check_codex_hook_trust,
    "hook_commands_executable": check_hook_commands_executable,
    "mcp_reachable": check_mcp_reachable,
    "memory_map_freshness": check_memory_map_freshness,
    "code_graph_freshness": check_code_graph_freshness,
    "rule_budget": check_rule_budget,
    "quarantined_secrets": check_quarantined_secrets,
    "wall_settings": check_wall_settings,
    "cabinets": check_cabinets,
    "legacy_personal": check_legacy_personal,
    "company_personal_notes": check_company_personal_notes,
    "extraction_backlog": check_extraction_backlog,
    "records_index": check_records_index,
    "container_roots": check_container_roots,
    "checksums": check_checksums,
    "launch_agent": check_launch_agent,
    "daily_run_overdue": check_daily_run_overdue,
}
# Checks that start processes or talk to servers; run(network=False) skips them entirely.
# launch_agent starts launchctl (whose installer timeout is 30 s), so SessionStart never runs it.
NETWORK_CHECKS = frozenset({"mcp_reachable", "launch_agent"})


def select(names: list[str] | None) -> list[str]:
    """The check names to run (None: all, in CHECKS order); ValueError names unknown ones."""
    selected = list(CHECKS) if names is None else list(names)
    unknown = [name for name in selected if name not in CHECKS]
    if unknown:
        raise ValueError("Unknown health check: " + ", ".join(unknown))
    return selected


def run(
    names: list[str] | None = None,
    network: bool = True,
    deadline: float | None = DEFAULT_DEADLINE_SECONDS,
    registry: Path | None = None,
) -> list[CheckResult]:
    """Run the checks in CHECKS order within `deadline` seconds (None: no limit).

    A check not started, or stopped between projects, when the deadline passes is a skipped
    DEADLINE_SKIPPED result: write_status keeps the last real one. SessionStart uses the
    default, under its HEALTH_CHECK_SECONDS bound; doctor and the LaunchAgent pass more.
    Store checks read the projects of `registry` (None: the default registry).
    """
    selected = select(names)
    state = _RunState(None if deadline is None else time.monotonic() + deadline, registry)
    state.full_run = network and deadline is None and NETWORK_CHECKS <= set(selected)
    token = _RUN.set(state)
    try:
        return [_run_one(name, network) for name in selected]
    finally:
        _RUN.reset(token)


def _run_one(name: str, network: bool) -> CheckResult:
    if name in NETWORK_CHECKS and not network:
        return CheckResult(name, False, SKIPPED, skipped=True)
    try:
        _check_deadline()
        result = CHECKS[name]()
    except _DeadlineReached:
        return CheckResult(name, False, DEADLINE_SKIPPED, skipped=True)
    except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
        result = CheckResult(
            name,
            False,
            f"check error: {type(exc).__name__}",
            f"project-context doctor --check {name}",
        )
    result.name = name
    result.detail = redact_secrets(str(result.detail))
    result.fix = redact_secrets(str(result.fix))
    result.paths = [redact_secrets(str(path)) for path in result.paths]
    return result


def load_status() -> dict[str, Any] | None:
    """The saved status, or None when it is missing, unreadable or not a status object."""
    data = read_json(status_path(), None, "utf-8")
    if not isinstance(data, dict) or not isinstance(data.get("checks"), list):
        return None
    for item in data["checks"]:
        # An older version saved a skipped network check as ok with no `skipped` key.
        if isinstance(item, dict) and item.get("detail") == SKIPPED and "skipped" not in item:
            item.update(skipped=True, ok=False)
    return data


def _is_skipped(result: CheckResult) -> bool:
    return result.skipped or result.detail in (SKIPPED, DEADLINE_SKIPPED)


def write_status(results: list[CheckResult]) -> Path:
    """Merge results into health.json. A skipped result keeps the last real one.

    `checked_at` moves when every offline check really ran, `network_checked_at` only when
    every network check did: an offline run never refreshes the network checks' freshness.
    A skipped result stored with no real one before it stays `skipped` and never counts as ok.

    The file is replaced atomically: a unique temp file in the same folder, fsynced, then
    os.replace, so concurrent writers never share or clobber a temp file and a reader never
    sees a partial file. The state folder is created (0700) only here.
    """
    from .spaces import state_dir

    state_dir()
    path = status_path()
    previous = load_status() or {}
    checks = {
        str(item["name"]): item
        for item in previous.get("checks", [])
        if isinstance(item, dict) and item.get("name") in CHECKS
    }
    for result in results:
        if _is_skipped(result) and result.name in checks:
            continue
        checks[result.name] = asdict(result)
        checks[result.name].pop("paths", None)  # doctor output only, never saved
        if _is_skipped(result):
            checks[result.name].update(ok=False, skipped=True)
    now = _now().isoformat()
    ran = {result.name for result in results if not _is_skipped(result)}
    data = {
        "version": STATUS_VERSION,
        "updated_at": now,
        "checked_at": now if set(CHECKS) - NETWORK_CHECKS <= ran else previous.get("checked_at"),
        "network_checked_at": (
            now if NETWORK_CHECKS <= ran else previous.get("network_checked_at")
        ),
        "ok": all(bool(item.get("ok")) for item in checks.values() if not item.get("skipped")),
        "checks": [checks[name] for name in CHECKS if name in checks],
    }
    handle, temp = tempfile.mkstemp(prefix=f".{STATUS_NAME}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
    return path


def is_stale(hours: int = 24) -> bool:
    """True when no run of every offline check finished within `hours` (or the saved time is
    unusable). Network checks are tracked separately in `network_checked_at`, which an offline
    run never refreshes, and do not affect this."""
    status = load_status()
    checked = _parse_time(status.get("checked_at")) if status else None
    if checked is None:
        return True
    age = _now() - checked
    return age > timedelta(hours=hours) or age < -FUTURE_TOLERANCE


def failures_for_card() -> list[str]:
    """At most CARD_LIMIT short `name: detail (fix: ...)` lines for the session-start card."""
    status = load_status()
    if not status:
        return []
    lines = []
    for item in status["checks"]:
        if not isinstance(item, dict) or item.get("ok") or item.get("skipped"):
            continue
        line = f"{item.get('name')}: {item.get('detail')}"
        if item.get("fix"):
            line += f" (fix: {item['fix']})"
        line = redact_secrets(line)
        if len(line) > CARD_LINE_CHARS:
            line = line[: CARD_LINE_CHARS - 1] + "…"
        lines.append(line)
    return lines[:CARD_LIMIT]
