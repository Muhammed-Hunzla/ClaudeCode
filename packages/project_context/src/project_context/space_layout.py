"""Space layout shared by the package and the installer.

`scripts/install-environment.py` runs on the system Python 3.9 and loads this file by path,
so it stays standard-library only with Python 3.9 syntax: no `match`, no `X | Y` unions,
no `tomllib`. It is the single source for spaces.py, wall_guard.py and generated settings.
"""

import json
import os
import re
import shlex
import sqlite3
import stat
from pathlib import Path
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple, Union

MARKER = ".company"
PERSONAL_ID = "personal"
PERSONAL_FOLDER = "Personal"
WORK_ROOT_ENV = "PROJECT_CONTEXT_WORK_ROOT"
STATE_DIR = ".project-context"  # under HOME; spaces.state_dir() is the package accessor
CONFIG_NAME = "config.toml"
# The registry every client uses, under HOME (identity.default_registry_dir is the package view).
REGISTRY_DIR = ".local/share/project-context"
REGISTRY_NAME = "registry.sqlite"
SUBDIRS = ("people", "notes", "notes/daily")
# client -> (environment variable, default folder under HOME, folder of per-space cabinets)
CLIENT_HOMES = {
    "claude-code": ("CLAUDE_CONFIG_DIR", ".claude", ".claude-spaces"),
    "codex": ("CODEX_HOME", ".codex", ".codex-spaces"),
}
# Native Claude Code plugin caches, relative to the Claude folder. A cache holding skills means
# Claude loads that plugin natively (its skills, agents and hooks). Shared by the installer
# (which then skips its own skill links) and the engine (which then leaves the code-map
# refresh to the plugin's hooks).
CLAUDE_PLUGIN_CACHES = {
    "superpowers": "plugins/cache/superpowers-marketplace/superpowers",
    "understand-anything": "plugins/cache/understand-anything/understand-anything",
}
PLUGIN_SKILL_MARKERS = "*/skills/*/SKILL.md"
# Toolchain and system paths a company session may read (never write).
SYSTEM_READ = (
    "/usr",
    "/bin",
    "/sbin",
    "/System",
    "/etc",
    "/private/etc",
    "/Library/Developer",
    "/opt/homebrew",
    "/Applications/Xcode.app",
)
HOME_READ = (
    ".cache",
    ".npm",
    ".cargo",
    ".rustup",
    ".pyenv",
    ".local/share/uv",
    ".local/bin",
    ".gitconfig",
    ".config/git",
    ".agents/skills",
    ".project-context-tools",
)
# Shared tooling inside the main client folders (never their transcripts or history).
SHARED_CONFIG = {
    "claude-code": (
        "CLAUDE.md",
        "rules",
        "skills",
        "agents",
        "commands",
        "hooks",
        "templates",
        "plugins",
    ),
    "codex": ("AGENTS.md", "plugins"),
}
# The shared environment repository (rules, skills, hooks, installer, engine) is the folder
# the main Claude folder's links point into (<repo>/home/<name>). Company sessions may read
# these parts of it, never write; its other entries (project memory, reports, scratch) stay
# walled like any personal location.
ENVIRONMENT_LINKS = ("CLAUDE.md", "rules", "skills", "hooks")
ENVIRONMENT_READ = (
    "home",
    "scripts",
    "packages",
    "config",
    "templates",
    "docs",
    "setup.sh",
    "README.md",
    "AGENTS.md",
)
# Read and write: device files such as /dev/null.
DEVICES = ("/dev",)

_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_PAIR = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"((?:[^"\\]|\\.)*)"\s*(?:#.*)?$')


def valid_id(value: str) -> bool:
    return bool(_ID.fullmatch(value))


def read_pairs(path: Path) -> Dict[str, str]:
    """Root-level `key = "text"` lines of a small TOML file; other syntax is ignored."""
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return {}
    return text_pairs(text)


def text_pairs(text: str) -> Dict[str, str]:
    """Root-level `key = "text"` lines of TOML text (see read_pairs)."""
    pairs: Dict[str, str] = {}
    for line in text.splitlines():
        if line.lstrip().startswith("["):
            break  # only root-level keys
        match = _PAIR.match(line)
        if match is None:
            continue
        try:
            pairs[match.group(1)] = json.loads('"' + match.group(2) + '"')
        except ValueError:
            continue
    return pairs


def marker_text(space_id: str, name: str, kind: str = "company") -> str:
    return "id = {}\nname = {}\nkind = {}\n".format(
        json.dumps(space_id), json.dumps(name), json.dumps(kind)
    )


def read_marker(folder: Path) -> Optional[Dict[str, str]]:
    """The marker in folder as {id, name, kind, root}; None when missing or invalid."""
    pairs = read_pairs(folder / MARKER)
    space_id = pairs.get("id", "")
    kind = pairs.get("kind", "company")
    if not valid_id(space_id) or kind not in ("company", "personal"):
        return None
    if (kind == "personal") != (space_id == PERSONAL_ID):
        return None
    return {
        "id": space_id,
        "name": pairs.get("name") or folder.name,
        "kind": kind,
        "root": str(folder),
    }


def _expand(value: str, home: Path) -> Path:
    if value == "~":
        return home
    if value.startswith("~/"):
        return home / value[2:]
    return Path(value)


def work_root(state: Path, home: Path, environ: Optional[Mapping[str, str]] = None) -> Path:
    """$PROJECT_CONTEXT_WORK_ROOT, else work_root in <state>/config.toml, else ~/Work."""
    override = (environ or {}).get(WORK_ROOT_ENV)
    if override:
        return _expand(override, home)
    configured = read_pairs(state / CONFIG_NAME).get("work_root")
    return _expand(configured, home) if configured else home / "Work"


def identity(path: Union[str, Path], strict: bool = False) -> Optional[Tuple[int, int]]:
    """(device, inode) of what path points at; equal for case variants and symlinks.

    None when path cannot be stat'ed; with strict, only a missing path gives None and any
    other error (permission, loop, I/O) raises, so callers can fail closed.
    """
    try:
        info = os.stat(str(path))
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError:
        if strict:
            raise
        return None
    return (info.st_dev, info.st_ino)


def _readable(folder: str) -> bool:
    """True when this process can both list and search folder."""
    try:
        with os.scandir(folder) as listing:
            next(listing, None)
        os.stat(os.path.join(folder, os.curdir))  # needs search permission on folder
    except OSError:
        return False
    return True


def _lineage(real: str) -> List[str]:
    """The parents of a real path, nearest first, up to "/"."""
    parents: List[str] = []
    parent = os.path.dirname(real)
    while parent != real:
        parents.append(parent)
        real, parent = parent, os.path.dirname(parent)
    return parents


class Survey(NamedTuple):
    spaces: List[Dict[str, str]]  # legitimate spaces plus personal (always present)
    walled: List[str]  # realpaths of walled folders
    legitimate: Dict[Tuple[int, int], Dict[str, str]]  # identity -> marker-backed space
    walled_keys: Set[Tuple[int, int]]  # identities of the walled folders that exist


def survey(root: Path) -> Survey:
    """Legitimate spaces plus personal, the walled folders, and their identities.

    A space is a valid marker in a direct child of root. Folders sharing an id are all left
    out (neither wins); so are a personal marker anywhere but root/Personal, a company
    marker in root/Personal, and a top-level symlink to the work root, to one of its
    ancestors or below its top level. When one candidate contains another, both are left
    out and both folders are walled (personal included). A symlink to a folder elsewhere
    works. Folders are compared by (st_dev, st_ino), so case variants and symlinks match.

    Walled: a work root that exists but cannot be listed or searched, and any top-level
    entry that cannot be stat'ed, listed or searched. Callers treat paths in them as
    `invalid:` (fail closed), never as personal. When the work root itself is walled the
    spaces list is just the personal fallback (`["personal"]`), while every path under
    the work root, Personal included, is walled.
    """
    walled: List[str] = []
    candidates: List[Tuple[Dict[str, str], Tuple[int, int], str]] = []
    real_root = os.path.realpath(str(root))
    try:
        root_info: Optional[os.stat_result] = os.stat(real_root)
    except (FileNotFoundError, NotADirectoryError):
        root_info = None
    except OSError:
        root_info = None
        walled.append(real_root)
    names: List[str] = []
    if root_info is not None and stat.S_ISDIR(root_info.st_mode):
        try:
            names = sorted(os.listdir(real_root))
            os.stat(os.path.join(real_root, os.curdir))
        except OSError:
            names = []
            walled.append(real_root)
    for name in names:
        child = root / name
        real = os.path.realpath(str(child))
        try:
            info = os.stat(str(child))
        except OSError:
            walled.append(real)
            continue
        if not stat.S_ISDIR(info.st_mode):
            continue
        if not _readable(str(child)):
            walled.append(real)
            continue
        entry = read_marker(child)
        if entry is None or (entry["kind"] == "personal") != (name == PERSONAL_FOLDER):
            continue
        candidates.append((entry, (info.st_dev, info.st_ino), real))
    if candidates and root_info is not None:
        root_key = (root_info.st_dev, root_info.st_ino)
        # The work root and its ancestors: a candidate there would swallow every space.
        above = {root_key}
        above.update(key for key in map(identity, _lineage(real_root)) if key is not None)
        keys = {key for _, key, _ in candidates}
        rejected: Set[Tuple[int, int]] = set()
        nested: Set[Tuple[int, int]] = set()
        for _, key, real in candidates:
            if key in above:
                rejected.add(key)
                continue
            holders: Set[Tuple[int, int]] = set()
            for depth, parent in enumerate(_lineage(real)):
                parent_key = identity(parent)
                if parent_key == root_key:
                    if depth:  # below the top level of the work root
                        rejected.add(key)
                        holders.clear()
                    break
                if parent_key in keys:
                    holders.add(parent_key)
            if holders:  # nested candidates: neither may claim the other's territory
                nested |= holders
                nested.add(key)
        walled.extend(real for _, key, real in candidates if key in nested)
        candidates = [item for item in candidates if item[1] not in rejected | nested]
    counts: Dict[str, int] = {}
    for entry, _, _ in candidates:
        counts[entry["id"]] = counts.get(entry["id"], 0) + 1
    unique = [(entry, key) for entry, key, _ in candidates if counts[entry["id"]] == 1]
    entries = [entry for entry, _ in unique]
    legitimate = {key: entry for entry, key in unique}
    if all(entry["id"] != PERSONAL_ID for entry in entries):
        entries.append(
            {
                "id": PERSONAL_ID,
                "name": "Personal",
                "kind": "personal",
                "root": str(root / PERSONAL_FOLDER),
            }
        )
    walled_keys = {key for key in map(identity, walled) if key is not None}
    return Survey(entries, walled, legitimate, walled_keys)


def scan(root: Path) -> List[Dict[str, str]]:
    """Legitimate spaces plus personal (see survey)."""
    return survey(root).spaces


def _inside(path: Path, root: Path) -> bool:
    path = Path(os.path.abspath(str(path)))
    root = Path(os.path.abspath(str(root)))
    return path == root or root in path.parents


def profile_environ(home: Path, environ: Mapping[str, str]) -> Mapping[str, str]:
    """The environment applies only when home is the real home (never to a test profile)."""
    real = Path(os.path.expanduser("~")).resolve()
    return environ if home.resolve() == real else {}


def client_home(
    client: str,
    home: Path,
    environ: Optional[Mapping[str, str]] = None,
    include_cabinets: bool = True,
) -> Path:
    """CLAUDE_CONFIG_DIR / CODEX_HOME when set, else ~/.claude or ~/.codex."""
    variable, default, cabinets = CLIENT_HOMES[client]
    value = (environ or {}).get(variable)
    if value:
        candidate = _expand(value, home)
        if include_cabinets or not _inside(candidate, home / cabinets):
            return candidate
    return home / default


def native_claude_plugin(claude_home: Path, name: str) -> bool:
    """True when the Claude folder's plugin cache holds the named native plugin's skills."""
    return any((claude_home / CLAUDE_PLUGIN_CACHES[name]).glob(PLUGIN_SKILL_MARKERS))


def main_client_home(client: str, home: Path, environ: Mapping[str, str]) -> Path:
    """Installer view: the user's main folder, never a per-space cabinet."""
    return client_home(client, home, profile_environ(home, environ), include_cabinets=False)


def cabinet(client: str, home: Path, space_id: str) -> Path:
    return home / CLIENT_HOMES[client][2] / space_id


PROFILE_PREFIX = "space-"


def environment_root(home: Path) -> Optional[str]:
    """The shared environment repository the main Claude folder links into, or None."""
    main = Path(home) / CLIENT_HOMES["claude-code"][1]
    for name in ENVIRONMENT_LINKS:
        link = main / name
        if not link.is_symlink():
            continue
        target = Path(os.path.realpath(str(link)))
        if target.name == name and target.parent.name == "home":
            return str(target.parent.parent)
    return None


def environment_read(home: Path) -> List[str]:
    """The shared parts of the environment repository that exist (read-only for companies)."""
    root = environment_root(home)
    if root is None:
        return []
    return [
        os.path.join(root, name)
        for name in ENVIRONMENT_READ
        if os.path.lexists(os.path.join(root, name))
    ]


def _environment_private(root: str) -> List[str]:
    """Entries of the environment repository that are not shared tooling."""
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return [root]  # unreadable: wall the whole repository
    return [os.path.join(root, name) for name in names if name not in ENVIRONMENT_READ]


def other_roots(
    space: Dict[str, str],
    spaces: List[Dict[str, str]],
    walled: Sequence[str] = (),
    personal: Optional[Sequence[str]] = None,
) -> List[str]:
    """Roots nobody in this space may reach: other spaces, walled folders, personal locations.

    With `personal` (see personal_locations) those paths stand in for the personal space's
    legacy `<work root>/Personal` entry, which then appears only when that folder exists (it
    is a non-company child of the work root). Without it the legacy entry is always listed.
    """
    roots = [
        entry["root"]
        for entry in spaces
        if entry["id"] != space["id"] and (personal is None or entry["kind"] != "personal")
    ]
    roots.extend(path for path in walled if path not in roots and path != space["root"])
    roots.extend(path for path in personal or () if path not in roots and path != space["root"])
    return roots


def registered_roots(registry: Optional[Path]) -> List[str]:
    """Project roots of a registry file, read-only; [] when it is missing or unreadable."""
    if registry is None or not Path(registry).is_file():
        return []
    try:
        uri = Path(os.path.abspath(str(registry))).as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=1)
        try:
            rows = db.execute("SELECT root FROM projects").fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return []
    return sorted({str(row[0]) for row in rows if isinstance(row[0], str) and row[0]})


def _contains(outer: str, inner: str) -> bool:
    """True when real path inner is outer or lies below it."""
    return inner == outer or inner.startswith(outer.rstrip("/") + "/")


def personal_locations(
    root: Path,
    found: "Survey",
    registered: Sequence[str] = (),
    environment: Optional[str] = None,
) -> List[str]:
    """Every personal location a company session must not reach (ADR 0015).

    Each direct child of the work root (files and folders) that is not a company folder,
    then each registered project root outside the work root that is not inside a company
    folder. Never the work root, a company folder or one of their ancestors (a deny rule
    there would wall the company off from itself); registered roots that no longer exist
    are left out. Company and walled folders are matched by identity too, so an alias
    (symlink) of one is skipped.
    """
    companies = [entry for entry in found.spaces if entry["kind"] == "company"]
    company_keys = {key for key in map(identity, (e["root"] for e in companies)) if key}
    company_keys.update(found.walled_keys)
    real_root = os.path.realpath(str(root))
    protected = [real_root] + [os.path.realpath(entry["root"]) for entry in companies]
    located: List[str] = []
    try:
        names = sorted(os.listdir(real_root))
    except OSError:
        names = []
    for name in names:
        child = str(root / name)
        if identity(child) in company_keys or os.path.realpath(child) in found.walled:
            continue
        located.append(child)
    for path in registered:
        real = os.path.realpath(path)
        if not os.path.isabs(path) or not os.path.isdir(real):
            continue
        if any(_contains(real, guarded) or _contains(guarded, real) for guarded in protected):
            continue  # inside the work root (covered above, or a company), or above it
        if path not in located:
            located.append(path)
    if environment is not None:  # its shared tooling stays readable (ENVIRONMENT_READ)
        real_environment = os.path.realpath(environment)
        replaced: List[str] = []
        for path in located:
            parts = _environment_private(path) if os.path.realpath(path) == real_environment else [path]
            replaced += [entry for entry in parts if entry not in replaced]
        located = replaced
    return located


def unsafe_reason(path: str) -> Optional[str]:
    """Why path cannot be written into a wall, or None: glob, control and relative paths, and
    paths that are not valid UTF-8, are refused rather than escaped."""
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return "path is not valid UTF-8: " + ascii(path)
    try:
        _plain_path(path)
    except ValueError as exc:
        return str(exc)
    return None


class WallInputs(NamedTuple):
    listed: List[Dict[str, str]]  # every survey space, unsafe roots included
    spaces: List[Dict[str, str]]  # survey spaces whose roots can be written into a wall
    walled: List[str]  # walled folders that can be written
    personal: List[str]  # personal locations that can be written (personal_locations)
    unsafe: Dict[str, str]  # path -> why it is left out of every wall


def wall_inputs(root: Path, registry: Optional[Path], home: Optional[Path] = None) -> WallInputs:
    """What every company wall is generated from: the one source for the installer's wall
    writer and doctor's stale-wall check. Unsafe paths are left out (and listed), so one odd
    folder name never freezes every space."""
    found = survey(root)
    environment = environment_root(home) if home is not None else None
    personal = personal_locations(root, found, registered_roots(registry), environment)
    unsafe: Dict[str, str] = {}
    for path in [entry["root"] for entry in found.spaces] + list(found.walled) + personal:
        reason = unsafe_reason(path)
        if reason:
            unsafe[path] = reason
    return WallInputs(
        found.spaces,
        [entry for entry in found.spaces if entry["root"] not in unsafe],
        [path for path in found.walled if path not in unsafe],
        [path for path in personal if path not in unsafe],
        unsafe,
    )


_PATTERN_CHARS = frozenset("*?[]\\{}")


def _plain_path(path: str) -> str:
    """path unchanged when no component can act as a glob/gitignore pattern, else ValueError.

    Claude Read/Edit rules are gitignore patterns and Codex filesystem keys may be globs, and
    how either escapes them is undocumented; so such paths are refused (fail closed), never
    escaped.
    """
    parts = path[1:].split("/")
    if (
        not path.startswith("/")
        or any(ord(char) < 32 or char == "\x7f" for char in path)
        or any(
            not part
            or _PATTERN_CHARS.intersection(part)
            or part[0] in ("!", "#")
            or part != part.strip()
            for part in parts
        )
    ):
        raise ValueError("path cannot be written into a deny rule safely: " + repr(path))
    return path


def plain_path(path: str) -> str:
    """Public name of _plain_path: path unchanged when walls can be written for it, else ValueError."""
    return _plain_path(path)


def _anchored(root: str) -> str:
    # Claude permission rules: // means absolute; a file is denied by its exact path
    if os.path.isfile(root):
        return "//" + _plain_path(root).lstrip("/")
    return "//" + _plain_path(root).lstrip("/") + "/**"


def claude_read_rule(root: str) -> str:
    """The Read deny rule claude_wall writes for root (doctor's stale-wall check reads it)."""
    return "Read(" + _anchored(root) + ")"


def claude_wall(
    space: Dict[str, str],
    spaces: List[Dict[str, str]],
    walled: Sequence[str] = (),
    personal: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Claude Code entries: file tools stay in the working folders; other spaces and
    personal locations (personal_locations) denied."""
    deny = [
        tool + "(" + _anchored(root) + ")"
        for root in other_roots(space, spaces, walled, personal)
        for tool in ("Read", "Edit", "Cd")
    ]
    values = {
        "blockReadsOutsideWorkingDirectories": True,
        "blockWritesOutsideWorkingDirectories": True,
    }
    return {"values": values, "deny": deny}


def codex_profile_name(space_id: str) -> str:
    return PROFILE_PREFIX + space_id


def _toml_string(value: str) -> str:
    """A TOML basic string: quotes, backslashes and control characters escaped."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _profile_line(path: str, mode: str) -> str:
    return _toml_string(_plain_path(path)) + " = " + _toml_string(mode)


def codex_deny_line(root: str) -> str:
    """The deny line codex_profile writes for root (doctor's stale-wall check reads it)."""
    return _profile_line(root, "deny")


def codex_profile(
    space: Dict[str, str],
    spaces: List[Dict[str, str]],
    home: Path,
    walled: Sequence[str] = (),
    personal: Optional[Sequence[str]] = None,
) -> List[str]:
    """TOML lines of the company's Codex permission profile (Codex beta permission profiles)."""
    name = codex_profile_name(space["id"])
    entries = [(space["root"], "write")]
    entries += [(root, "deny") for root in other_roots(space, spaces, walled, personal)]
    entries += [(path, "write") for path in DEVICES]
    entries += [
        (path, "read") for path in SYSTEM_READ if os.path.exists(path) and not os.path.islink(path)
    ]
    entries += [(str(home / rel), "read") for rel in HOME_READ if (home / rel).exists()]
    entries += [(path, "read") for path in environment_read(home)]
    main = home / CLIENT_HOMES["codex"][1]
    entries += [
        (str(main / rel), "read") for rel in SHARED_CONFIG["codex"] if (main / rel).exists()
    ]
    lines = [
        "[permissions." + name + "]",
        "",
        "[permissions." + name + ".filesystem]",
        '":root" = "deny"',
        '":minimal" = "read"',
        '":tmpdir" = "write"',
        '":slash_tmp" = "write"',
    ]
    seen: Set[str] = set()
    for path, mode in entries:
        if path not in seen:
            seen.add(path)
            lines.append(_profile_line(path, mode))
    return lines


def codex_selection(space: Dict[str, str], profiles: bool) -> List[str]:
    """Root-level keys that select the profile, or the documented workspace-write fallback."""
    root = _plain_path(space["root"])
    if profiles:
        return ["default_permissions = " + _toml_string(codex_profile_name(space["id"]))]
    return [
        'sandbox_mode = "workspace-write"',
        "sandbox_workspace_write.writable_roots = [" + _toml_string(root) + "]",
    ]


def envrc_lines(space: Dict[str, str], home: Path) -> List[str]:
    return [
        "export "
        + CLIENT_HOMES[client][0]
        + "="
        + shlex.quote(str(cabinet(client, home, space["id"])))
        for client in ("claude-code", "codex")
    ]


def shell_alternative(space: Dict[str, str], home: Path) -> str:
    """One line that does what the .envrc does, for shells without direnv."""
    return "cd " + shlex.quote(space["root"]) + " && " + " && ".join(envrc_lines(space, home))
