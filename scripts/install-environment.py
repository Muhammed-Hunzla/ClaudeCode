#!/usr/bin/env python3
"""Owned-entry-only dual-client configuration. No trust state is synthesized."""

import argparse
import difflib
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
START = "<!-- project-context:managed:start -->"
END = "<!-- project-context:managed:end -->"
OWNER = "project-context-environment"


def load(path):
    return json.loads(path.read_text()) if path.exists() else {}


def write(path, content, backup=True):
    """Replace path atomically as UTF-8; backup=False skips the copy of a file we created."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return
    if (
        backup
        and path.exists()
        and not path.with_name(path.name + ".pre-project-context").exists()
    ):
        shutil.copy2(path, path.with_name(path.name + ".pre-project-context"))
    # Keep the replaced file's permissions: private configs (0600) must stay private.
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    temp = path.with_name(path.name + ".project-context-tmp")
    data = content.encode("utf-8")  # an unencodable (surrogate) value fails before any write
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        os.fchmod(handle.fileno(), mode)
        handle.write(data)
    temp.replace(path)


def _toml_key_path(text):
    parts, current, quote = [], "", None
    for char in text:
        if quote:
            if char == quote:
                quote = None
            else:
                current += char
        elif char in "\"'":
            quote = char
        elif char == ".":
            parts.append(current.strip())
            current = ""
        else:
            current += char
    parts.append(current.strip())
    return tuple(parts)


def toml_paths(text):
    """Defined tables, keys and header lines of a TOML document.

    Line-based and Python 3.9 compatible (the installer runs on the system python3,
    which lacks tomllib). Understands bare, quoted and dotted keys, so the installer
    never declares a table or key the user already defined in another spelling.
    """
    tables, keys, headers = set(), set(), {}
    table = ()
    for index, line in enumerate(text.splitlines()):
        stripped = line.strip()
        header = re.match(r"^\[\[?([^\[\]=]+)\]\]?\s*(?:#.*)?$", stripped)
        if header:
            table = _toml_key_path(header.group(1))
            tables.add(table)
            headers.setdefault(table, index)
            continue
        assignment = re.match(r"""^([A-Za-z0-9_\-."' ]+?)\s*=""", stripped)
        if assignment:
            key = table + _toml_key_path(assignment.group(1))
            keys.add(key)
            # Dotted keys define their intermediate tables. A header's parents are only
            # implicit and may still be declared later, so they are not recorded.
            tables.update(key[:length] for length in range(len(table) + 1, len(key)))
    return tables, keys, headers


def block(path, content, unlink=False):
    text = path.read_text() if path.exists() else ""
    if unlink and START not in text:
        return
    if START in text:
        left, rest = text.split(START, 1)
        if END not in rest:
            raise ValueError("Incomplete managed block: " + str(path))
        _, right = rest.split(END, 1)
        text = left + right.lstrip("\n")
    if not unlink:
        text = text.rstrip("\n") + "\n\n" + START + "\n" + content + "\n" + END + "\n"
    write(path, text)


def rules_router():
    paths = sorted((ROOT / "home/rules").glob("*.md"))
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in paths)).hexdigest()[:16]
    lines = [
        "Canonical shared working rules (source revision " + digest + ").",
        "Read these canonical files when their concern applies; workflow.md and project-context.md govern each task.",
        "Existing repository instructions and explicit user instructions retain precedence.",
        "Client-specific Claude command syntax and attribution must be adapted truthfully for the active client.",
    ]
    return "\n".join(lines + ["- " + str(p) for p in paths])


def bindings(client, profile, home=None):
    home = home or client_home(client, profile)
    base = (home if client == "claude-code" else profile / ".agents") / "skills"
    result = [
        (base / p.name, p)
        for p in sorted((ROOT / "home/skills").iterdir())
        if (p / "SKILL.md").is_file()
    ]
    if client == "claude-code":
        result += [
            (
                home / name,
                ROOT / name if name == "templates" else ROOT / "home" / name,
            )
            for name in ("rules", "agents", "commands", "hooks", "templates")
        ]
    return result


JOURNAL_NAME = ".project-context-install.json"


def hook_command(binary, client):
    """The owned hook command. Never change it: Codex trust hashes the registered command."""
    return shlex.quote(str(binary)) + " hook --client " + client


def governance_command(event):
    return "bash " + shlex.quote(str(ROOT / "home/hooks/client-governance.sh")) + " " + event


def hook_config(client, home):
    """The hook file of a client folder: Claude settings.json, Codex hooks.json."""
    return home / ("settings.json" if client == "claude-code" else "hooks.json")


def mutate_hooks(path, command, events, unlink=False, handler_fields=None):
    handler_fields = handler_fields or {}
    if unlink and not path.exists():
        return
    data = load(path)
    hooks = data.setdefault("hooks", {})
    for event in events:
        remaining = []
        for group in hooks.get(event, []):
            group = dict(group)
            group["hooks"] = [
                h for h in group.get("hooks", []) if h.get("statusMessage") != OWNER
            ]
            if group["hooks"]:
                remaining.append(group)
        if not unlink:
            remaining.append(
                {
                    "hooks": [
                        dict(
                            {
                                "type": "command",
                                "command": command,
                                "statusMessage": OWNER,
                            },
                            **handler_fields.get(event, {})
                        )
                    ]
                }
            )
        if not unlink and event in ("SessionStart", "PostToolUse"):
            governance = governance_command(event)
            remaining.append(
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": governance,
                            "statusMessage": OWNER,
                        }
                    ]
                }
            )
        if remaining:
            hooks[event] = remaining
        else:
            hooks.pop(event, None)
    write(path, json.dumps(data, indent=2) + "\n")


def client_contract(client):
    return load(ROOT / "config/clients" / (client + ".json"))


def link_prefix(client, profile):
    """The folder holding a client's owned links: the Claude folder, or ~/.agents for Codex."""
    return client_home(client, profile) if client == "claude-code" else profile / ".agents"


def stale_owned_links(owned, prefixes=None):
    """Owned links whose source is gone (a removed skill): still our dangling symlink, inside
    one of the given folders (any folder when None)."""
    stale = []
    for dest, source in owned.items():
        path = Path(dest)
        if prefixes is not None and not any(
            dest.startswith(str(prefix) + "/") for prefix in prefixes
        ):
            continue
        if Path(source).exists() or not path.is_symlink() or os.readlink(path) != source:
            continue
        stale.append(path)
    return stale


def prune_stale_links(stale, profile, owned, backups):
    """Move stale owned links aside (backup convention) and restore any path they replaced.

    Each link gets its own new folder (mkdtemp under a time stamp), so two links with the same
    name, moved in the same instant, never land on one another.
    """
    moved = []
    for dest in stale:
        root = profile / ".project-context-backups"
        root.mkdir(parents=True, exist_ok=True)
        folder = tempfile.mkdtemp(prefix=str(time.time_ns()) + "-", dir=str(root))
        aside = Path(folder) / dest.name
        shutil.move(str(dest), str(aside))
        owned.pop(str(dest), None)
        original = backups.pop(str(dest), None)
        if original and (Path(original).exists() or Path(original).is_symlink()):
            shutil.move(original, str(dest))
        moved.append((dest, aside))
    return moved


CAPABILITY_MANIFEST = ROOT / "config/environment-capabilities.json"
DERIVED_KINDS = ("rule", "skill", "template")
CONFIGURATION_TESTED = "configuration-tested"


def _skill_description(path):
    for line in path.read_text().splitlines()[1:]:
        if line.strip() == "---":
            break
        if line.startswith("description:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    return ""


DERIVED_BINDINGS = {
    "rule": {
        "claude-code": "native rules link",
        "codex": "managed absolute-path instruction router",
    },
    "skill": {
        "claude-code": "native skill link",
        "codex": "native skill link; existing directories are collision blockers",
    },
    "template": {
        "claude-code": "templates link",
        "codex": "bootstrap uses canonical repository templates",
    },
}


def derived_capabilities():
    """Rule, skill and template entries, generated from the files on disk."""
    found = []
    for path in sorted((ROOT / "home/rules").glob("*.md")):
        heading = path.read_text().splitlines()[0].lstrip("# ").strip()
        found.append(("rule", path.stem, path, "Always-on rule: " + heading))
    for path in sorted((ROOT / "home/skills").glob("*/SKILL.md")):
        found.append(("skill", path.parent.name, path, _skill_description(path)))
    templates = ROOT / "templates"
    for path in sorted(p for p in templates.rglob("*") if p.is_file()):
        name = path.relative_to(templates).as_posix().replace("/", ".")
        found.append(("template", name, path, "Additive governance template"))
    return [
        {
            "id": kind + "." + name,
            "source": path.relative_to(ROOT).as_posix(),
            "behavior": behavior,
            "required": True,
            "clients": dict(DERIVED_BINDINGS[kind]),
            "tested_status": CONFIGURATION_TESTED,
        }
        for kind, name, path, behavior in found
    ]


def capability_manifest():
    """The hand-written manifest plus the derived entries it does not override."""
    manifest = load(CAPABILITY_MANIFEST)
    listed = manifest.get("capabilities", [])
    ids = {item.get("id") for item in listed}
    manifest["capabilities"] = listed + [
        item for item in derived_capabilities() if item["id"] not in ids
    ]
    return manifest


def install_capabilities(profile):
    sources = load(ROOT / "config/clients/mcp.json")["upstream_sources"]
    for name, repository in sources.items():
        destination = profile / ".project-context-tools" / name
        if not destination.exists():
            destination.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "clone", "--depth", "1", repository, str(destination)],
                check=True,
            )
    ua = profile / ".project-context-tools/understand-anything"
    subprocess.run(["pnpm", "install", "--frozen-lockfile"], cwd=ua, check=True)
    subprocess.run(
        ["pnpm", "--filter", "@understand-anything/core", "build"], cwd=ua, check=True
    )


_MODULES = {}


def capabilities_module():
    """scripts/external-capabilities.py, loaded once; it also owns the space-layout loader."""
    if "capabilities" not in _MODULES:
        spec = importlib.util.spec_from_file_location(
            "external_capabilities", ROOT / "scripts/external-capabilities.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _MODULES["capabilities"] = module
    return _MODULES["capabilities"]


def space_layout():
    return capabilities_module().load_layout()


def client_home(client, profile):
    return capabilities_module().client_home(client, profile)


def claude_state_file(home, profile):
    """Claude keeps .claude.json beside its default folder, or inside CLAUDE_CONFIG_DIR."""
    return profile / ".claude.json" if home == profile / ".claude" else home / ".claude.json"


def locate_capabilities(profile):
    module = capabilities_module()
    return {
        name: module.locate(profile, name)
        for name in ("superpowers", "understand-anything", "ui-ux-pro-max")
    }


# Native plugin caches (profile-relative; the client folder may be CLAUDE_CONFIG_DIR or
# CODEX_HOME). A cache holding skills means the client already loads them natively. The Claude
# caches and the skill marker live in space_layout, which the engine shares; they are read on
# use, never at import (doctor loads this file without its neighbours).
CODEX_SUPERPOWERS_CACHE = ".codex/plugins/cache/openai-curated/superpowers"


def claude_plugin_caches():
    """space_layout.CLAUDE_PLUGIN_CACHES, profile-relative like CODEX_SUPERPOWERS_CACHE."""
    return {name: ".claude/" + cache for name, cache in space_layout().CLAUDE_PLUGIN_CACHES.items()}


def _in_client_home(home, cache):
    """A profile-relative plugin cache path inside the given client folder."""
    return home / Path(*Path(cache).parts[1:])


def upstream_bindings(client, profile, capabilities, home=None):
    home = home or client_home(client, profile)
    base = profile / ".agents/skills" if client == "codex" else home / "skills"
    result = []
    for name, source in capabilities.items():
        if client == "claude-code":
            native = name if name in claude_plugin_caches() else "understand-anything"
            if space_layout().native_claude_plugin(home, native):
                continue
        if name == "understand-anything":
            result.extend(
                (base / path.name, path)
                for path in sorted((source / "skills").iterdir())
                if (path / "SKILL.md").is_file()
            )
        elif name == "superpowers" and (
            client == "claude-code"
            or not list(
                _in_client_home(client_home("codex", profile), CODEX_SUPERPOWERS_CACHE).glob(
                    "*/skills/using-superpowers/SKILL.md"
                )
            )
        ):
            # Native Codex plugin discovery already owns these; only link as fallback.
            result.extend(
                (base / path.name, path)
                for path in sorted(source.iterdir())
                if (path / "SKILL.md").is_file()
            )
    return result


def remove_toml_block(text, label, separator=None):
    """Text without the managed block. With separator (exact mode, see managed_lines) only
    the block's own line end and that separator before it go, so removal is byte-exact."""
    start, end = (
        "# project-context:" + label + ":start",
        "# project-context:" + label + ":end",
    )
    if start in text:
        left, rest = text.split(start, 1)
        if end not in rest:
            raise ValueError("Malformed managed TOML block: " + label)
        _, right = rest.split(end, 1)
        if separator is None:
            return left + right.lstrip("\n")
        if right.startswith("\n"):
            right = right[1:]
        if separator and left.endswith(separator):
            left = left[: -len(separator)]
        return left + right
    return text


def _own_entries(target, entries, owned, unlink=False):
    """Add list entries the user does not already have; remove only ones this installer added."""
    if unlink:
        target[:] = [entry for entry in target if entry not in owned]
        del owned[:]
        return
    for entry in entries:
        if entry not in target:
            target.append(entry)
            owned.append(entry)


def _own_value(container, key, value, owned, owned_key, unlink=False):
    """Set a scalar only when unset; on unlink remove it only if it still holds our value."""
    if unlink:
        if owned_key in owned and container.get(key) == owned[owned_key]:
            container.pop(key, None)
        owned.pop(owned_key, None)
        return
    if key not in container:
        container[key] = value
        owned[owned_key] = value


def _created_marks(journal):
    return journal.setdefault("created_containers", [])


def _claim_container(parent, key, factory, mark, journal):
    """Return parent[key], creating it and journaling `mark` when the user had none."""
    if key not in parent:
        parent[key] = factory()
        marks = _created_marks(journal)
        if mark not in marks:  # a reinstall after the user reset the file: one mark only
            marks.append(mark)
    return parent[key]


def _prune_container(parent, key, mark, journal):
    """Drop parent[key] only if empty and created by this installer."""
    marks = _created_marks(journal)
    if mark in marks and not parent.get(key):
        parent.pop(key, None)
    if mark in marks and key not in parent:
        # Every copy: journals written before _claim_container deduplicated hold repeats.
        marks[:] = [entry for entry in marks if entry != mark]


def _own_settings_list(data, section, entries, owned, journal, unlink=False):
    """Own list entries under data["permissions"][section], pruning only what we created."""
    if unlink:
        permissions = data.get("permissions")
        if isinstance(permissions, dict) and isinstance(permissions.get(section), list):
            _own_entries(permissions[section], entries, owned, True)
            _prune_container(permissions, section, "permissions." + section, journal)
            _prune_container(data, "permissions", "permissions", journal)
        else:
            del owned[:]
        return
    permissions = _claim_container(data, "permissions", dict, "permissions", journal)
    target = _claim_container(
        permissions, section, list, "permissions." + section, journal
    )
    _own_entries(target, entries, owned, False)


def extraction_permissions(client, home, journal, unlink=False):
    """Authorize only the three local extraction operations requested by the user."""
    tools = ("claim_extraction", "complete_extraction", "extraction_status")
    if client == "claude-code":
        path = home / "settings.json"
        if unlink and not path.exists():
            return
        data = load(path)
        owned = journal.setdefault("extraction_permissions", [])
        entries = ["mcp__project-context__" + tool for tool in tools]
        _own_settings_list(data, "allow", entries, owned, journal, unlink)
        write(path, json.dumps(data, indent=2) + "\n")
        return
    path = home / "config.toml"
    if unlink and not path.exists():
        return
    text = remove_toml_block(
        path.read_text() if path.exists() else "", "extraction-tools"
    )
    if not unlink:
        additions = []
        tables = toml_paths(text)[0]
        for tool in tools:
            # Explicit existing policy remains user-owned, however it is spelled.
            if ("mcp_servers", "project-context", "tools", tool) not in tables:
                additions.extend(
                    [
                        "[mcp_servers.project-context.tools." + tool + "]",
                        'approval_mode = "approve"',
                    ]
                )
        if additions:
            text = (
                text.rstrip()
                + "\n\n# project-context:extraction-tools:start\n"
                + "\n".join(additions)
                + "\n# project-context:extraction-tools:end\n"
            )
    write(path, text)


# Unanchored (gitignore-style) so the "!" carve-outs, which are read relative to the
# current directory, can negate them. Each carve-out must follow the rule it negates;
# _own_entries appends in list order, so that order survives user lists and re-runs.
ENV_DENY_RULES = (".env", ".env.*", "!.env.example", "!.env.sample", "!.env.template")
SECRET_DENY = [
    tool + "(" + rule + ")" for tool in ("Read", "Edit") for rule in ENV_DENY_RULES
] + [
    "Read(//**/*.pem)",
    "Read(//**/*.key)",
    "Read(~/.ssh/**)",
    "Read(~/.aws/**)",
    "Read(~/.config/gh/**)",
]


def security_settings(client, home, journal, unlink=False):
    """Phase A: secret-path denies, transcript retention, feedback opt-outs, Codex env policy."""
    if client == "claude-code":
        path = home / "settings.json"
        if unlink and not path.exists():
            return
        data = load(path)
        owned_deny = journal.setdefault("security_deny", [])
        _own_settings_list(data, "deny", SECRET_DENY, owned_deny, journal, unlink)
        values = journal.setdefault("security_values", {})
        _own_value(data, "cleanupPeriodDays", 14, values, "cleanupPeriodDays", unlink)
        if unlink and not isinstance(data.get("env"), dict):
            env = {}
        elif unlink:
            env = data["env"]
        else:
            env = _claim_container(data, "env", dict, "env", journal)
        for name in ("DISABLE_FEEDBACK_COMMAND", "CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY"):
            _own_value(env, name, "1", values, "env." + name, unlink)
        if unlink:
            _prune_container(data, "env", "env", journal)
        write(path, json.dumps(data, indent=2) + "\n")
        return
    path = home / "config.toml"
    if unlink and not path.exists():
        return
    text = remove_toml_block(path.read_text() if path.exists() else "", "shell-env-policy")
    tables, keys, _ = toml_paths(text)
    if not unlink and ("shell_environment_policy",) not in tables | keys:
        text = (
            text.rstrip()
            + "\n\n# project-context:shell-env-policy:start\n"
            + "[shell_environment_policy]\nignore_default_excludes = false\n"
            + "# project-context:shell-env-policy:end\n"
        )
    write(path, text)


# Mirror of project_context.fs_safety.is_secret_path: the installer runs on the system
# python3 (3.9) and cannot import the package; test_fs_safety asserts the two agree.
ENV_FILE = re.compile(r"(?:^|/)\.env(?:\.[^/]+)?$", re.IGNORECASE)
ENV_TEMPLATE = re.compile(r"(?:^|/)\.env\.(?:example|sample|template)$", re.IGNORECASE)
SECRET_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
SECRET_FILE_NAMES = (".envrc", "secrets.json", ".netrc")
SECRET_FILE_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa")
SECRET_DOC_SUFFIXES = (".md", ".rst", ".txt", ".adoc")
SECRET_DIRS = (".git", ".ssh", ".aws")
SECRET_HOME_DIRS = ((".ssh",), (".aws",), (".config", "gh"))


def _env_file(path):
    """secret_guard.is_env_file: the only check that strips quotes and whitespace."""
    path = path.strip().strip("'\"")
    return bool(ENV_FILE.search(path)) and not ENV_TEMPLATE.search(path)


def _secret_name(name):
    name = name.lower()
    return bool(
        _env_file(name)
        or name in SECRET_FILE_NAMES
        or name.endswith(SECRET_FILE_SUFFIXES)
        or name.startswith(SECRET_FILE_PREFIXES)
        or (name.startswith("credentials") and not name.endswith(SECRET_DOC_SUFFIXES))
    )


def _lower_parts(path):
    return tuple(part.lower() for part in Path(path).parts)


def secret_file(path, root=None):
    """Whether path names a credential file or sits under a credential directory."""
    text = str(path)
    candidate = Path(os.path.expanduser(text) if text.startswith("~") else text)
    if _env_file(candidate.as_posix().lower()) or _secret_name(candidate.name):
        return True
    below = candidate
    if root is not None:
        try:
            below = candidate.relative_to(root)
        except ValueError:
            pass
    if any(part in SECRET_DIRS for part in _lower_parts(below)):
        return True
    try:
        homes = {Path.home(), Path.home().resolve()}
        candidates = {candidate, candidate.resolve()}
    except (OSError, RuntimeError):
        return False
    for home in homes:
        for sub in SECRET_HOME_DIRS:
            base = _lower_parts(home) + sub
            if any(_lower_parts(c)[: len(base)] == base for c in candidates):
                return True
    return False


HASH_CHUNK = 1024 * 1024
HASH_SKIP = ("__pycache__", ".DS_Store")
DRIFT_CLASSES = (
    "missing",
    "retargeted",
    "replaced-by-file",
    "dangling",
    "source-changed",
    "user-edited",
    # The file is still there but holds none of the installer's entries.
    "owned-removed",
    # Unreadable, not UTF-8, unparseable JSON, or a managed block whose end precedes its start.
    "unreadable",
)
# `home/` is the live source, so a changed source is reported but is not a failure.
INFO_DRIFT = ("source-changed",)
# Only the client's own TOML blocks; space blocks in the main config belong to spaces.
TOML_BLOCK = re.compile(
    r"# project-context:(doc-limit|hooks-feature|mcp|extraction-tools|shell-env-policy):start\n"
    r".*?# project-context:\1:end",
    re.S,
)


def file_sha256(path):
    """SHA-256 read in chunks (Python 3.9 has no hashlib.file_digest)."""
    digest = hashlib.sha256()
    with open(str(path), "rb") as handle:
        for chunk in iter(lambda: handle.read(HASH_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tree_sha256(path):
    """Hash a file, or every file under a directory by relative path.

    Links are never followed: a link (to a file or a directory, dangling or looping) adds
    only its target string. Secret files, `.git`/`.ssh`/`.aws` and caches are skipped,
    names included, so their content never reaches a hash.
    """
    path = Path(path)
    if not path.is_dir():
        if path.is_file() and not secret_file(path):
            return file_sha256(path)
        return hashlib.sha256(b"").hexdigest()
    digest = hashlib.sha256()
    for base, dirs, files in os.walk(str(path)):
        here = Path(base)
        links = [name for name in dirs if (here / name).is_symlink()]
        dirs[:] = sorted(
            name
            for name in dirs
            if name not in links and name not in HASH_SKIP and name.lower() not in SECRET_DIRS
        )
        for name in sorted(files + links):
            if name in HASH_SKIP or _secret_name(name):
                continue
            full = here / name
            digest.update(str(full.relative_to(path)).encode() + b"\0")
            try:
                if full.is_symlink():
                    digest.update(b"link:" + os.readlink(str(full)).encode())
                else:
                    digest.update(file_sha256(full).encode())
            except OSError:
                digest.update(b"unreadable")
    return digest.hexdigest()


def _dotted(data, key):
    for part in key.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(part)
    return data


def _owned_hook_parts(data):
    hooks = data.get("hooks") if isinstance(data, dict) else None
    parts = []
    for event, groups in (hooks if isinstance(hooks, dict) else {}).items():
        for group in groups if isinstance(groups, list) else []:
            for handler in group.get("hooks", []) if isinstance(group, dict) else []:
                if isinstance(handler, dict) and handler.get("statusMessage") == OWNER:
                    parts.append(json.dumps([event, handler], sort_keys=True))
    return sorted(parts)


class Unreadable(ValueError):
    """An owned file that cannot be read, decoded or parsed (drift class `unreadable`)."""


def _owned_json_parts(path, data, journal):
    if path.name == ".claude.json":
        registry = data.get("mcpServers")
        registry = registry if isinstance(registry, dict) else {}
        owned = journal.get("mcp", {}).get("claude-code", {})
        return sorted(
            json.dumps([name, registry[name]], sort_keys=True)
            for name in owned
            if name in registry
        )
    parts = _owned_hook_parts(data)
    if path.name == "settings.json":
        owned_entries = set(journal.get("security_deny", [])) | set(
            journal.get("extraction_permissions", [])
        )
        permissions = data.get("permissions")
        permissions = permissions if isinstance(permissions, dict) else {}
        parts += sorted(
            "permission:" + entry
            for section in ("allow", "deny")
            if isinstance(permissions.get(section), list)
            for entry in permissions[section]
            if isinstance(entry, str) and entry in owned_entries
        )
        parts += sorted(
            "value:" + key + "=" + json.dumps(_dotted(data, key))
            for key in journal.get("security_values", {})
        )
    return parts


def owned_digest(path, journal):
    """Hash of only the installer-owned content of a merged file; None if absent or empty.

    Only the digest is kept: user values (an `env` key, other MCP servers) never enter it.
    Raises Unreadable when the file cannot be read, decoded or parsed.
    """
    path = Path(path)
    if not path.is_file() or path.is_symlink() or secret_file(path):
        return None
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise Unreadable(type(exc).__name__)
    if path.suffix == ".json":
        try:
            data = json.loads(text)
        except ValueError:
            raise Unreadable("unparseable JSON")
        if not isinstance(data, dict):
            raise Unreadable("JSON is not an object")
        parts = _owned_json_parts(path, data, journal)
    elif path.suffix == ".toml":
        parts = [match.group(0) for match in TOML_BLOCK.finditer(text)]
    elif START in text and END in text:
        if text.index(END) < text.index(START):
            raise Unreadable("managed block end precedes its start")
        parts = [text[text.index(START) : text.index(END)]]
    else:
        parts = []
    if not parts:
        return None
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def instructions_file(client, home):
    """The client's instruction file that carries the managed rules-router block."""
    return home / ("CLAUDE.md" if client == "claude-code" else "AGENTS.md")


def owned_files(client, profile):
    """Merged files this installer owns entries in, in the client's main folder."""
    home = client_home(client, profile)
    second = (
        claude_state_file(home, profile) if client == "claude-code" else home / "config.toml"
    )
    return (hook_config(client, home), second, instructions_file(client, home))


def client_manifest(client, profile, journal, client_bindings):
    links = journal.get("links", {})
    entries = {}
    for dest, source in client_bindings:
        if links.get(str(dest)) == str(source) and not secret_file(dest):
            entries[str(dest)] = {
                "kind": "symlink",
                "target": str(source),
                "source_sha256": tree_sha256(source),
            }
    for path in owned_files(client, profile):
        digest = owned_digest(path, journal)
        if digest is not None:
            entries[str(path)] = {"kind": "entries", "sha256": digest}
    return entries


def shared_manifest(journal):
    agent = journal.get("launch_agent")
    if not isinstance(agent, dict) or "path" not in agent or "sha256" not in agent:
        return {}
    return {agent["path"]: {"kind": "file", "sha256": agent["sha256"]}}


def _classify(path, entry, journal):
    kind = entry.get("kind")
    if kind == "symlink":
        if not path.is_symlink():
            return "replaced-by-file" if path.exists() else "missing"
        if os.readlink(str(path)) != entry.get("target"):
            return "retargeted"
        if not path.exists():
            return "dangling"
        if tree_sha256(path.resolve()) != entry.get("source_sha256"):
            return "source-changed"
        return None
    if path.is_symlink():
        return "retargeted"
    if not path.is_file():
        return "missing"
    if kind == "file":
        return None if file_sha256(path) == entry.get("sha256") else "user-edited"
    current = owned_digest(path, journal)
    if current is None:
        return "owned-removed"
    return None if current == entry.get("sha256") else "user-edited"


def classify(path, entry, journal):
    """One of DRIFT_CLASSES, or None when the owned item is as installed. Never raises."""
    try:
        return _classify(Path(path), entry if isinstance(entry, dict) else {}, journal)
    except Exception:  # --check and the health check must report drift, never crash
        return "unreadable"


def manifest_drift(journal, groups=None):
    """Drift of every recorded item, or only of the named manifest groups."""
    recorded = journal.get("manifest")
    recorded = recorded if isinstance(recorded, dict) else {}
    drift = []
    for group in sorted(recorded):
        if groups is not None and group not in groups:
            continue
        entries = recorded[group] if isinstance(recorded[group], dict) else {}
        for path, entry in sorted(entries.items()):
            found = classify(path, entry, journal)
            if found:
                drift.append({"path": path, "drift": found})
    return drift


def update_manifest(journal, profile, clients, all_bindings, unlink, every_client):
    """Record each client's manifest after its final write; drop it on unlink.

    Groups are computed independently. A failed group loses its old entries (stale ones
    would report false drift) and is named in `manifest_error` with the exception type
    only: never a message, path or content.
    """
    recorded = journal.get("manifest")
    if not isinstance(recorded, dict):
        recorded = journal["manifest"] = {}
    errors = journal.get("manifest_error")
    errors = dict(errors) if isinstance(errors, dict) else {}
    errors.pop("all", None)
    # A partial unlink keeps the shared group: the other client still uses it.
    groups = list(clients) + (["shared"] if not unlink or every_client else [])
    for group in groups:
        recorded.pop(group, None)
        errors.pop(group, None)
        if unlink:
            continue
        try:
            if group == "shared":
                recorded[group] = shared_manifest(journal)
            else:
                recorded[group] = client_manifest(group, profile, journal, all_bindings[group])
        except Exception as exc:  # one group's failure must not cost the others
            errors[group] = type(exc).__name__
    if not recorded:
        journal.pop("manifest", None)
    if errors:
        journal["manifest_error"] = errors
    else:
        journal.pop("manifest_error", None)


LAUNCH_LABEL = "com.project-context.health"
# The agent's search PATH (launchd starts it with almost none). No HOME-derived entries.
LAUNCH_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
LAUNCHCTL_TIMEOUT = 30
LAUNCHCTL_STUB_ENV = "PROJECT_CONTEXT_LAUNCHCTL_STUB"


def _launchctl(args):
    """Run launchctl -> (code, output). Never hangs; a missing launchctl is (1, message).

    PROJECT_CONTEXT_LAUNCHCTL_STUB=<file> appends the call to that file and returns (0, "").
    """
    stub = os.environ.get(LAUNCHCTL_STUB_ENV)
    if stub:
        with open(stub, "a") as handle:
            handle.write(" ".join(args) + "\n")
        return 0, ""
    try:
        result = subprocess.run(
            ["launchctl"] + list(args),
            capture_output=True,
            text=True,
            timeout=LAUNCHCTL_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return result.returncode, (result.stdout or "") + (result.stderr or "")


def _launch_domain():
    return "gui/" + str(os.getuid())


def launch_agent_path(profile):
    """The plist location, from the profile (HOME) given at call time."""
    return Path(profile) / "Library/LaunchAgents" / (LAUNCH_LABEL + ".plist")


def launch_agent_disabled(label=LAUNCH_LABEL):
    """True when the user turned the agent off (System Settings > Login Items). Never raises."""
    try:
        _, output = _launchctl(["print-disabled", _launch_domain()])
        pattern = r'"' + re.escape(label) + r'"\s*=>\s*(?:disabled|true)'
        return bool(re.search(pattern, output or ""))
    except Exception:  # health reads this: report not-disabled rather than crash
        return False


# `launchctl print` exit status for a service launchd does not know (ESRCH-style 113).
LAUNCHCTL_NO_SERVICE = 113


def launch_agent_state(label=LAUNCH_LABEL):
    """"loaded", "not-loaded" (launchd has no such service) or "unknown" (launchctl
    missing, failed or timed out). Never raises."""
    try:
        code, _ = _launchctl(["print", _launch_domain() + "/" + label])
    except Exception:  # health reads this: report unknown rather than crash
        return "unknown"
    if code == 0:
        return "loaded"
    return "not-loaded" if code == LAUNCHCTL_NO_SERVICE else "unknown"


def launch_agent_loaded(label=LAUNCH_LABEL):
    """True only when launchd reports the agent loaded. Never raises."""
    return launch_agent_state(label) == "loaded"


LAUNCH_LOGS = (".project-context/logs/health.out.log", ".project-context/logs/health.err.log")
# Commands health looks up with shutil.which besides the MCP servers (check_cabinets).
LAUNCH_EXTRA_COMMANDS = ("direnv",)


def launch_agent_search_path(profile, binary, selected=()):
    """The agent's PATH, fixed at install time: dirs only, deterministic, de-duplicated.

    launchd starts agents with a minimal PATH, so health's `shutil.which` lookups would
    fail for commands under ~/.local/bin, nvm, volta or uv. Order: the pinned runtime's dir,
    ~/.local/bin (if present), the dirs of the registered MCP stdio commands and of
    LAUNCH_EXTRA_COMMANDS as found on the installer's PATH (in name order), then LAUNCH_PATH.
    """
    dirs = [str(binary.parent)]
    local_bin = profile / ".local/bin"
    if local_bin.is_dir():
        dirs.append(str(local_bin))
    definitions = load(ROOT / "config/clients/mcp.json").get("servers", {})
    commands = [
        definitions[name].get("command")
        for name in sorted(set(selected))
        if isinstance(definitions.get(name), dict)
    ]
    for command in sorted({c for c in commands + list(LAUNCH_EXTRA_COMMANDS) if c}):
        found = shutil.which(command)
        if found and os.path.isabs(found):
            dirs.append(os.path.dirname(found))
    dirs += LAUNCH_PATH.split(":")
    unique = []
    for entry in dirs:
        if entry and os.path.isabs(entry) and ":" not in entry and entry not in unique:
            unique.append(entry)
    return ":".join(unique)


def launch_agent_plist(profile, binary, selected=()):
    """Daily network-enabled `doctor` (no deadline) of the pinned runtime (the hook binary).

    No secrets in the plist (PATH dirs and HOME only); logs go to the state dir only.
    """
    return plistlib.dumps(
        {
            "Label": LAUNCH_LABEL,
            # --any-space: launchd starts it in /, which the CLI refuses while walls exist.
            # The user's installer grants it; the command guard denies the flag to agents.
            "ProgramArguments": [str(binary), "doctor", "--any-space"],
            "StartCalendarInterval": {"Hour": 9, "Minute": 30},
            "RunAtLoad": True,
            "ProcessType": "Background",
            "EnvironmentVariables": {
                "PATH": launch_agent_search_path(profile, binary, selected),
                "HOME": str(profile),
            },
            "StandardOutPath": str(profile / LAUNCH_LOGS[0]),
            "StandardErrorPath": str(profile / LAUNCH_LOGS[1]),
        }
    )


def _launch_logs(profile):
    """Private logs every run: dir 0700; missing log files pre-created 0600.

    launchd opens StandardOutPath/StandardErrorPath for append and keeps an existing file's
    mode, so pre-creating them stops launchd creating them world-readable under its umask.
    """
    logs = (profile / LAUNCH_LOGS[0]).parent
    logs.mkdir(parents=True, exist_ok=True)
    logs.chmod(0o700)
    for relative in LAUNCH_LOGS:
        log = profile / relative
        if not log.exists() and not log.is_symlink():
            os.close(os.open(str(log), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def launch_agent(profile, binary, journal, unlink=False, selected=()):
    """Write and journal the daily `project-context doctor` agent; load it later.

    Returns None when nothing should be loaded, else whether the plist changed: pass that to
    `load_launch_agent` after the final journal write, so the RunAtLoad run never reads a
    missing or stale journal. Unlink unloads and removes it at once. Never `launchctl
    disable`s. A user-edited or unowned plist is left in place.
    """
    if sys.platform != "darwin":
        return None
    path = launch_agent_path(profile)
    owned = journal.get("launch_agent")
    owned = owned if isinstance(owned, dict) else None
    service = _launch_domain() + "/" + LAUNCH_LABEL
    if unlink:
        if owned is None:
            return None
        _launchctl(["bootout", service])  # errors ignored: it may not be loaded
        if (
            path.is_file()
            and not path.is_symlink()
            and file_sha256(path) == owned.get("sha256")
        ):
            path.unlink()
        elif path.exists() or path.is_symlink():
            print(
                "LaunchAgent changed since install; left in place: " + str(path)
                + ". It will load again at next login. To remove it: launchctl bootout "
                + service + "; rm " + shlex.quote(str(path)),
                file=sys.stderr,
            )
        journal.pop("launch_agent", None)
        return None
    present = path.exists() or path.is_symlink()
    if present and owned is None:
        print("Existing LaunchAgent is not owned; left in place: " + str(path), file=sys.stderr)
        return None
    _launch_logs(profile)
    if present and (
        path.is_symlink() or not path.is_file() or file_sha256(path) != owned.get("sha256")
    ):
        print("LaunchAgent was edited; keeping your version: " + str(path), file=sys.stderr)
        return None
    content = launch_agent_plist(profile, binary, selected)
    digest = hashlib.sha256(content).hexdigest()
    changed = not (present and owned.get("sha256") == digest)
    if changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".project-context-tmp")
        temp.write_bytes(content)
        temp.chmod(0o644)
        temp.replace(path)
    journal["launch_agent"] = {"label": LAUNCH_LABEL, "path": str(path), "sha256": digest}
    return changed


def load_launch_agent(profile, changed):
    """(Re)load the agent after the journal is final. A user-disabled agent stays off."""
    if launch_agent_disabled():
        print(
            "Daily health LaunchAgent is turned off in System Settings; not re-enabling it. "
            "Turn it on there if you want daily checks."
        )
        return
    if not changed and launch_agent_loaded():
        return
    if changed:
        _launchctl(["bootout", _launch_domain() + "/" + LAUNCH_LABEL])  # may not be loaded
    code, output = _launchctl(["bootstrap", _launch_domain(), str(launch_agent_path(profile))])
    if code:
        print("LaunchAgent bootstrap failed (" + str(code) + "): " + output.strip(), file=sys.stderr)


# --- Rehearsal (./setup.sh --rehearse) ---------------------------------------------------
# The owned files (owned_files), bindings, journaled paths and plugin-cache skill markers
# are copied into the rehearsal HOME. Settings may hold env values: the HOME is 0700, output
# shows paths and counts only, and the HOME is always removed.
# Each client folder (CLAUDE_CONFIG_DIR / CODEX_HOME honoured) is rehearsed as this folder.
REHEARSE_CLIENT_FOLDERS = (("claude-code", ".claude"), ("codex", ".codex"))
REHEARSE_STUB = "launchctl.log"
# Journal lists and maps of owned entries that --unlink must leave empty. (A
# created_containers mark may stay while the user's values fill it: _leftover_containers.)
REHEARSE_OWNED_KEYS = ("extraction_permissions", "security_deny", "security_values")
# New after install + --unlink by exact name only: the launchctl stub log, the journal and
# the LaunchAgent logs --unlink deliberately keeps. Write backups and moved-aside links also stay.
REHEARSE_KEPT = LAUNCH_LOGS + (REHEARSE_STUB, JOURNAL_NAME)
REHEARSE_KEPT_SUFFIX = ".pre-project-context"
REHEARSE_KEPT_PREFIX = ".project-context-backups/"
REHEARSE_SIGNALS = (signal.SIGTERM, signal.SIGHUP)
DIFF_LIMIT = 2 * 1024 * 1024


def tree_snapshot(root):
    """{relative path: (kind, value)} for files and links; linked directories are not entered."""
    root = Path(root)
    result = {}
    for base, dirs, files in os.walk(str(root)):
        for name in list(dirs) + list(files):
            full = Path(base) / name
            relative = str(full.relative_to(root))
            if full.is_symlink():
                result[relative] = ("link", os.readlink(str(full)))
            elif full.is_file():
                try:
                    result[relative] = ("file", file_sha256(full))
                except OSError:
                    result[relative] = ("file", "unreadable")
    return result


def _values_still_held(path, journal):
    """The journal with security_values narrowed to keys `path` still holds unchanged.

    owned_digest lists every journaled value key, present or not; --unlink removes a value
    only while it is still ours, so an absent or user-changed key is not residue.
    """
    values = journal.get("security_values")
    if path.name != "settings.json" or not isinstance(values, dict) or not values:
        return journal
    try:
        data = load(path) if path.is_file() else {}
    except (OSError, ValueError):
        return journal  # owned_digest reports it as unreadable
    data = data if isinstance(data, dict) else {}
    held = dict((key, value) for key, value in values.items() if _dotted(data, key) == value)
    return dict(journal, security_values=held)


def residue(home, journal, before=None):
    """Installer-owned items still present in `home` (after --unlink there should be none).

    Owned files are judged by owned_digest (hooks, permission entries, values, MCP servers,
    the client's own TOML blocks, the managed instruction block). With `before` (a
    tree_snapshot taken before the install), every other new file is a problem unless it is
    named in REHEARSE_KEPT, is a write backup or a moved-aside link (or an older install's backup).
    """
    home = Path(home)
    problems = []
    owned = set()
    for client, _ in REHEARSE_CLIENT_FOLDERS:
        for path in owned_files(client, home):
            relative = str(path.relative_to(home))
            owned.add(relative)
            try:
                if owned_digest(path, _values_still_held(path, journal)) is not None:
                    problems.append(relative + ": owned entries remain")
            except Unreadable as exc:
                problems.append(relative + ": unreadable (" + str(exc) + ")")
    for dest in journal.get("links", {}):
        if Path(dest).is_symlink():
            problems.append("owned link remains: " + dest)
    if launch_agent_path(home).exists():
        problems.append("LaunchAgent plist remains")
    if before is not None:
        for relative in sorted(set(tree_snapshot(home)) - set(before)):
            if not (
                relative in owned
                or relative in REHEARSE_KEPT
                or relative.endswith(REHEARSE_KEPT_SUFFIX)
                or relative.startswith(REHEARSE_KEPT_PREFIX)
            ):
                problems.append("unexpected file after unlink: " + relative)
    return problems


def _journal_problems(stage, journal, clients):
    """Journal keys that disagree with the stage just run: "install" or "unlink" (both)."""
    prefix = "journal after " + stage + ": "
    problems = []
    hooks = journal.get("hooks")
    hooks = hooks if isinstance(hooks, dict) else {}
    if stage == "install":
        failed = journal.get("manifest_error")
        if failed:
            names = sorted(failed) if isinstance(failed, dict) else ["?"]
            problems.append(prefix + "manifest_error for " + ", ".join(names))
        manifest = journal.get("manifest")
        manifest = manifest if isinstance(manifest, dict) else {}
        for client in clients:
            if client not in manifest:
                problems.append(prefix + "no manifest for " + client)
            if client not in hooks:
                problems.append(prefix + "no hooks entry for " + client)
        if sys.platform == "darwin" and not isinstance(journal.get("launch_agent"), dict):
            problems.append(prefix + "no launch_agent")
        return problems
    for key in ("manifest", "manifest_error", "launch_agent"):
        if key in journal:
            problems.append(prefix + key + " remains")
    if hooks:
        problems.append(prefix + "hooks remain for " + ", ".join(sorted(hooks)))
    if journal.get("links"):
        problems.append(prefix + str(len(journal["links"])) + " links remain")
    for key in REHEARSE_OWNED_KEYS:
        if journal.get(key):
            problems.append(prefix + key + " remains")
    mcp = journal.get("mcp")
    left = sorted(name for name, owned in (mcp.items() if isinstance(mcp, dict) else []) if owned)
    if left:
        problems.append(prefix + "mcp entries remain for " + ", ".join(left))
    return problems


def _leftover_containers(settings, journal):
    """Container marks still journaled after --unlink, judged against the settings file.

    _prune_container keeps a mark while the user's own values fill the container; a mark
    whose container is gone, or a container left empty, is residue.
    """
    try:
        data = load(settings) if settings.is_file() else {}
    except (OSError, ValueError):
        return [str(settings.name) + ": unreadable"]
    data = data if isinstance(data, dict) else {}
    problems = []
    for mark in journal.get("created_containers", []):
        value = _dotted(data, mark)
        if value is None:
            problems.append("created_containers mark without its container: " + mark)
        elif not value:
            problems.append("created container left empty: " + mark)
    return problems


def _rehearsal_layout(source):
    """[(source path, HOME-relative path)], most specific first.

    Each client folder (CLAUDE_CONFIG_DIR / CODEX_HOME honoured) is rehearsed as the temp
    HOME's .claude / .codex, and Claude's state file as .claude.json. A client folder outside
    the profile raises ValueError: the rehearsal reads nothing outside the profile.
    """
    layout = [(source, "")]
    for client, folder in REHEARSE_CLIENT_FOLDERS:
        home = client_home(client, source)
        if home == source or not home.is_relative_to(source):
            raise ValueError("client folder outside the profile: " + str(home))
        layout.append((home, folder))
        if client == "claude-code":
            layout.append((claude_state_file(home, source), ".claude.json"))
    return sorted(layout, key=lambda pair: -len(pair[0].parts))


def _home_relative(path, layout):
    """Where a source path lands in the rehearsal HOME; None outside the profile."""
    path = Path(path)
    for origin, relative in layout:
        if path == origin:
            return relative or None
        if path.is_relative_to(origin):
            inner = str(path.relative_to(origin))
            return relative + "/" + inner if relative else inner
    return None


def _staging_plan(source, journal, layout):
    """[(HOME-relative path, source path)] the installer may read or write: owned files,
    bindings, journaled links, the LaunchAgent and the plugin-cache skill markers."""
    origins = []
    for client, _ in REHEARSE_CLIENT_FOLDERS:
        origins += list(owned_files(client, source))
        origins += [dest for dest, _ in bindings(client, source)]
    links = journal.get("links")
    origins += [Path(dest) for dest in (links if isinstance(links, dict) else {})]
    agent = journal.get("launch_agent")
    if isinstance(agent, dict) and agent.get("path"):
        origins.append(Path(agent["path"]))
    claude, codex = client_home("claude-code", source), client_home("codex", source)
    caches = [_in_client_home(claude, cache) for cache in claude_plugin_caches().values()]
    caches.append(_in_client_home(codex, CODEX_SUPERPOWERS_CACHE))
    for cache in caches:
        origins += sorted(cache.glob(space_layout().PLUGIN_SKILL_MARKERS))
    plan = {}
    for origin in origins:
        relative = _home_relative(origin, layout)
        if relative and relative not in plan:
            plan[relative] = Path(origin)
    return sorted(plan.items())


def _secret_names(source):
    """copytree ignore: credential files and folders are never copied."""

    def ignore(folder, names):
        return [name for name in names if secret_file(Path(folder) / name, source)]

    return ignore


def _copy_entry(source, origin, target, relative):
    """Copy one owned path `origin` (inside `source`, only read) to `target`/`relative`;
    1 when copied, else 0.

    Ancestors become real folders, so no installer write can leave `target`. Links keep an
    absolute target (relative ones are resolved). A folder below a linked ancestor becomes a
    link to its resolved target. Credential files are never copied.
    """
    dest = target / relative
    if secret_file(origin, source) or dest.exists() or dest.is_symlink():
        return 0
    if not (origin.exists() or origin.is_symlink()):
        return 0
    parts = Path(relative).parts
    if any(target.joinpath(*parts[:depth]).is_symlink() for depth in range(1, len(parts))):
        return 0
    inner = origin.relative_to(source).parts
    linked_ancestor = any(
        source.joinpath(*inner[:depth]).is_symlink() for depth in range(1, len(inner))
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    if origin.is_symlink():
        text = os.readlink(str(origin))
        os.symlink(text if os.path.isabs(text) else os.path.realpath(str(origin)), str(dest))
    elif origin.is_dir() and linked_ancestor:
        os.symlink(os.path.realpath(str(origin)), str(dest))
    elif origin.is_dir():
        shutil.copytree(str(origin), str(dest), symlinks=True, ignore=_secret_names(source))
    else:
        shutil.copy2(str(origin), str(dest))
    return 1


def _stage_profile(source, home, journal, layout=None):
    """Copy the owned paths of `source` into `home` (only skill markers of plugin caches)."""
    layout = layout or _rehearsal_layout(source)
    return sum(
        _copy_entry(source, origin, home, relative)
        for relative, origin in _staging_plan(source, journal, layout)
    )


def _rebase_journal(journal, source, home, layout=None):
    """The journal for the rehearsal HOME: profile paths mapped like the staged files,
    backups and spaces dropped.

    Space files live in real project folders, so the rehearsal never sees them. A journal
    path outside the profile raises ValueError (the rehearsal stops before any copy).
    """
    data = json.loads(json.dumps(journal))
    layout = layout or _rehearsal_layout(source)

    def move(text):
        relative = _home_relative(str(text), layout)
        if relative is None:
            raise ValueError("journal path outside the profile: " + str(text))
        return str(home / relative)

    data.pop("spaces", None)
    data["backups"] = {}
    links = data.get("links")
    data["links"] = {
        move(dest): origin for dest, origin in (links if isinstance(links, dict) else {}).items()
    }
    hooks = data.get("hooks")
    for entry in hooks.values() if isinstance(hooks, dict) else []:
        if isinstance(entry, dict) and "config" in entry:
            entry["config"] = move(entry["config"])
    agent = data.get("launch_agent")
    if isinstance(agent, dict) and "path" in agent:
        agent["path"] = move(agent["path"])
    main_codex = data.get("main_codex")
    if isinstance(main_codex, dict) and isinstance(main_codex.get("created_files"), list):
        main_codex["created_files"] = [move(path) for path in main_codex["created_files"]]
    manifest = data.get("manifest")
    if isinstance(manifest, dict):
        data["manifest"] = {
            group: {move(path): entry for path, entry in entries.items()}
            for group, entries in manifest.items()
            if isinstance(entries, dict)
        }
    return data


def _rehearsal_env(home):
    """Everything HOME-derived points inside the rehearsal HOME; launchctl is stubbed."""
    env = dict(
        os.environ,
        HOME=str(home),
        CLAUDE_CONFIG_DIR=str(home / ".claude"),
        CODEX_HOME=str(home / ".codex"),
        PYTHONDONTWRITEBYTECODE="1",
    )
    env[space_layout().WORK_ROOT_ENV] = str(home / "Work")
    env[LAUNCHCTL_STUB_ENV] = str(home / REHEARSE_STUB)
    return env


def _installer_command(profile, args, binary, extra, client=None):
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--profile-root",
        str(profile),
        "--capability-root",
        str(args.capability_root.expanduser().resolve()),
        "--runtime-command",
        str(binary),
    ]
    for name in args.mcp:
        command += ["--mcp", name]
    client = client or args.client
    if client != "both":
        command += ["--client", client]
    return command + list(extra)


# Refusals the install flags resolve on a real run: (message prefix, flag attribute).
REHEARSE_INSTALLABLE = (
    ("Install upstream capability first:", "install_capabilities"),
    ("Runtime executable missing:", "install_runtime"),
)
REHEARSE_INSTALLABLE_TAG = " (would be installed by --"


def _real_install_refusals(source, args, binary, workdir):
    """What a real install of `source` would refuse, from a read-only `--check` of it.

    `--check` returns before any write (main), only reads the profile, and prints its
    refusals to stderr; with the install flags it still installs nothing (those steps come
    after its return). Bytecode writes and launchctl are switched off for it as well. A
    refusal the given install flag resolves is tagged with REHEARSE_INSTALLABLE_TAG.
    """
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env[LAUNCHCTL_STUB_ENV] = str(workdir / ("real-check-" + REHEARSE_STUB))
    flags = [
        "--" + attribute.replace("_", "-")
        for _, attribute in REHEARSE_INSTALLABLE
        if getattr(args, attribute, False)
    ]
    result = subprocess.run(
        _installer_command(source, args, binary, ["--check"] + flags),
        env=env,
        cwd="/",
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    refusals = []
    for line in result.stderr.splitlines():
        line = line.strip()
        for prefix, attribute in REHEARSE_INSTALLABLE:
            if line.startswith(prefix) and getattr(args, attribute, False):
                line += REHEARSE_INSTALLABLE_TAG + attribute.replace("_", "-") + ")"
        if line and line not in refusals:
            refusals.append(line)
    if result.returncode and not refusals:
        refusals.append("--check exited " + str(result.returncode))
    return refusals


def _not_rehearsed(source, journal):
    """What this profile has that the rehearsal cannot cover (paths and names only)."""
    notes = []
    spaces = journal.get("spaces")
    if isinstance(spaces, dict) and spaces:
        notes.append(
            "spaces " + ", ".join(sorted(spaces)) + ": walls, .envrc and cabinets live in "
            "real project folders"
        )
    claude = client_home("claude-code", source)
    for folder in (claude / "skills", source / ".agents/skills"):
        if folder.is_symlink():
            notes.append(
                "symlinked skills folder " + str(folder) + " -> " + os.readlink(str(folder))
                + ": a real install refuses to add new skills inside it, the rehearsal uses a"
                " real folder (the read-only check of the real profile reports that refusal)"
            )
    for client, folder in REHEARSE_CLIENT_FOLDERS:
        home = client_home(client, source)
        if home != source / folder:
            notes.append(
                "the exact location of custom client folder " + str(home)
                + " (rehearsed as " + folder + ")"
            )
    return notes


def _rehearse_installer(home, args, binary, extra, client=None):
    """Run this installer against the rehearsal HOME -> (exit code, combined output)."""
    result = subprocess.run(
        _installer_command(home, args, binary, extra, client),
        env=_rehearsal_env(home),
        cwd=str(home),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        check=False,
    )
    return result.returncode, result.stdout or ""


def _print_output(output):
    for line in output.splitlines():
        print("  " + line)


def _line_counts(old, new):
    """(added, removed) lines, or None for a large or non-text file. Never prints content."""
    try:
        if old.stat().st_size > DIFF_LIMIT or new.stat().st_size > DIFF_LIMIT:
            return None
        before = old.read_text(encoding="utf-8").splitlines()
        after = new.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    added = removed = 0
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    for tag, start, stop, new_start, new_stop in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            removed += stop - start
        if tag in ("replace", "insert"):
            added += new_stop - new_start
    return added, removed


def _print_diffs(baseline, home, before, after):
    """Changed paths with line counts (never content: owned files may hold env values)."""
    changed = 0
    for relative in sorted(set(before) | set(after)):
        old, new = before.get(relative), after.get(relative)
        if old == new:
            continue
        changed += 1
        if old is None:
            print("added: " + relative + (" -> " + new[1] if new[0] == "link" else ""))
        elif new is None:
            print("removed: " + relative)
        elif old[0] == new[0] == "file":
            counts = _line_counts(baseline / relative, home / relative)
            detail = " (+%d -%d lines)" % counts if counts else " (not compared)"
            print("changed: " + relative + detail)
        else:
            print("changed: " + relative + " (" + old[0] + " -> " + new[0] + ")")
    print(str(changed) + " owned path(s) changed")


def _check_problems(home, args, binary):
    """`--check` right after the install must pass and report no drift."""
    code, output = _rehearse_installer(home, args, binary, ["--check"])
    problems = [
        "check after install: " + line.strip()
        for line in output.splitlines()
        if line.startswith(("Drift (", "Manifest error"))
    ]
    if code:
        _print_output(output)
        problems.append("check after install failed (exit " + str(code) + ")")
    return problems


def _selftest_problems(binary, home):
    """The runtime's selftest (it uses its own throwaway HOME); names failed cases only."""
    result = subprocess.run(
        [str(binary), "selftest"],
        env=_rehearsal_env(home),
        cwd="/",
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    try:
        outcome = json.loads(result.stdout)
    except ValueError:
        outcome = None
    # A pass needs both exit 0 and the JSON's own "ok": true (never exit 0 alone).
    if result.returncode == 0 and isinstance(outcome, dict) and outcome.get("ok") is True:
        return []
    try:
        cases = outcome.get("cases", [])
        failed = [str(case.get("name")) for case in cases if not case.get("ok")]
    except (AttributeError, TypeError):
        failed = []
    return [
        "selftest failed (exit " + str(result.returncode) + ")"
        + (": " + ", ".join(failed) if failed else "")
    ]


class _ExitSignals:
    """SIGTERM/SIGHUP raise SystemExit (like Ctrl-C), so `finally` removes the temp HOME.

    mode "defer" holds a signal until release() (the temp folder is created but not yet
    recorded); "ignore" drops repeats while the cleanup runs. Handlers are set in the main
    thread only, and restore() brings back the previous ones.
    """

    def __init__(self, mode="raise"):
        self.mode, self.pending, self.previous = mode, None, {}

    def _handle(self, signum, _frame):
        if self.mode == "defer":
            self.pending = signum
        elif self.mode == "raise":
            raise SystemExit(128 + signum)

    def install(self):
        for number in REHEARSE_SIGNALS:
            try:
                self.previous[number] = signal.signal(number, self._handle)
            except ValueError:  # only the main thread may set handlers
                pass

    def release(self):
        self.mode = "raise"
        if self.pending is not None:
            raise SystemExit(128 + self.pending)

    def restore(self):
        for number, handler in self.previous.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


def _print_notes(notes):
    if notes:
        print("Not rehearsed:")
        for note in notes:
            print("  - " + note)


def _stage_journal(home, stage, failures):
    """The rehearsal journal after a stage; an unreadable one is a failure, never a crash."""
    try:
        journal = load(home / JOURNAL_NAME)
    except (OSError, ValueError):
        journal = None
    if not isinstance(journal, dict):
        failures.append("journal after " + stage + ": unreadable")
        return {}
    return journal


def _rehearse_in(workdir, source, journal, args, binary):
    home = workdir / "home"
    home.mkdir(mode=0o700)
    home.chmod(0o700)
    try:
        layout = _rehearsal_layout(source)
        rebased = _rebase_journal(journal, source, home, layout)
    except ValueError as exc:
        print("Rehearsal stopped: " + str(exc), file=sys.stderr)
        return 1
    notes = _not_rehearsed(source, journal)
    refusals = _real_install_refusals(source, args, binary, workdir)
    staged = _stage_profile(source, home, journal, layout)
    if journal:
        write(home / JOURNAL_NAME, json.dumps(rebased, indent=2) + "\n", backup=False)
    print(
        "Rehearsing in a temporary HOME (removed afterwards): " + str(home) + "; "
        + str(staged) + " owned path(s) copied from " + str(source)
    )
    baseline = workdir / "baseline"
    shutil.copytree(str(home), str(baseline), symlinks=True)
    before = tree_snapshot(home)
    failures = []
    code, output = _rehearse_installer(home, args, binary, [])
    _print_output(output)
    if code:
        failures.append("install failed (exit " + str(code) + ")")
    print("Changes a real install would make:")
    _print_diffs(baseline, home, before, tree_snapshot(home))
    installed = _stage_journal(home, "install", failures)
    clients = ["claude-code", "codex"] if args.client == "both" else [args.client]
    if not failures:
        failures += _journal_problems("install", installed, clients)
        failures += _check_problems(home, args, binary)
        failures += _selftest_problems(binary, home)
    # Always unlink both clients: a partial unlink keeps the shared LaunchAgent.
    code, output = _rehearse_installer(home, args, binary, ["--unlink"], client="both")
    if code:
        _print_output(output)
        failures.append("unlink failed (exit " + str(code) + ")")
    unlinked = _stage_journal(home, "unlink", failures)
    failures += _journal_problems("unlink", unlinked, ["claude-code", "codex"])
    failures += _leftover_containers(hook_config("claude-code", home / ".claude"), unlinked)
    failures += residue(home, installed, before)
    installable = [line for line in refusals if REHEARSE_INSTALLABLE_TAG in line]
    refused = [line for line in refusals if REHEARSE_INSTALLABLE_TAG not in line]
    print(
        "Read-only check of the real profile: "
        + (str(len(refused)) + " refusal(s)" if refused else "no refusals")
    )
    for line in installable:
        print("  " + line)
    failures += ["real install would refuse: " + refusal for refusal in refused]
    _print_notes(notes)
    if failures:
        for failure in failures:
            print("Rehearsal problem: " + failure, file=sys.stderr)
        return 1
    print("Rehearsal passed: install, check, selftest and --unlink left no residue.")
    return 0


def rehearse(args):
    """Practice install: copy owned paths to a temp HOME, install, diff, check, self-test,
    unlink, then look for residue. The source profile is only read; the temp HOME (0700) is
    removed afterwards, also on failure, SIGTERM or SIGHUP."""
    source = args.profile_root.expanduser().resolve()
    binary = (args.runtime_command or source / ".local/bin/project-context").expanduser().absolute()
    if not os.access(str(binary), os.X_OK):
        print(
            "Rehearsal needs the installed runtime: " + str(binary) + " (run ./setup.sh first)",
            file=sys.stderr,
        )
        return 1
    try:
        journal = load(source / JOURNAL_NAME)
    except (OSError, ValueError) as exc:
        journal = exc
    if not isinstance(journal, dict):
        print("Rehearsal stopped: unreadable journal " + str(source / JOURNAL_NAME), file=sys.stderr)
        return 1
    # A signal before the temp folder is recorded in `workdir` waits for release().
    workdir = None
    signals = _ExitSignals("defer")
    signals.install()
    try:
        workdir = Path(tempfile.mkdtemp(prefix="project-context-rehearse-")).resolve()
        signals.release()
        workdir.chmod(0o700)
        return _rehearse_in(workdir, source, journal, args, binary)
    finally:
        signals.mode = "ignore"
        try:
            if workdir is not None:
                shutil.rmtree(str(workdir), ignore_errors=True)
        finally:
            signals.restore()


# Codex stops reading AGENTS.md instruction files at this many bytes (default 32 KiB).
CODEX_DOC_LIMIT = 65536


def codex_doc_limit(client, home, unlink=False):
    """Own a root-level Codex project_doc_max_bytes unless the user already set one."""
    if client != "codex":
        return
    path = home / "config.toml"
    if unlink and not path.exists():
        return
    text = remove_toml_block(path.read_text() if path.exists() else "", "doc-limit")
    keys = toml_paths(text)[1]
    if not unlink and ("project_doc_max_bytes",) not in keys:
        # Root keys must precede every table header, so the owned block goes first.
        text = (
            "# project-context:doc-limit:start\n"
            + "project_doc_max_bytes = "
            + str(CODEX_DOC_LIMIT)
            + "\n# project-context:doc-limit:end\n"
            + text
        )
    write(path, text)


def native_registrations(client, profile, home, binary, selected, unlink=False, journal=None):
    definitions = load(ROOT / "config/clients/mcp.json")["servers"]
    servers = {"project-context": {"command": str(binary), "args": ["mcp"]}}
    servers.update({name: definitions[name] for name in selected})
    if client == "claude-code":
        path = claude_state_file(home, profile)
        data = load(path)
        registry = data.setdefault("mcpServers", {})
        owned_registry = journal.setdefault("mcp", {}).setdefault(client, {})
        if unlink:
            for name, owned in list(owned_registry.items()):
                if registry.get(name) == owned:
                    registry.pop(name, None)
                owned_registry.pop(name, None)
        else:
            for name, entry in servers.items():
                owned = dict(entry, type="stdio")
                if name not in registry or registry[name] == owned_registry.get(name):
                    registry[name] = owned
                    owned_registry[name] = owned
        write(path, json.dumps(data, indent=2) + "\n")
        return
    path = home / "config.toml"
    if unlink and not path.exists():
        return
    text = path.read_text() if path.exists() else ""
    text = remove_toml_block(text, "mcp")
    text = remove_toml_block(text, "hooks-feature")
    if not unlink:
        additions = []
        tables, keys, headers = toml_paths(text)
        feature_block = (
            "# project-context:hooks-feature:start\n{}\n# project-context:hooks-feature:end"
        )
        if ("features", "hooks") in keys:
            pass  # An explicit user choice, including false, stays user-owned.
        elif ("features",) in headers:
            lines = text.splitlines()
            lines.insert(headers[("features",)] + 1, feature_block.format("hooks = true"))
            text = "\n".join(lines) + "\n"
        elif ("features",) in tables:
            # Defined only through dotted root keys; a [features] header would redeclare it.
            text = feature_block.format("features.hooks = true") + "\n" + text
        else:
            additions += ["[features]", "hooks = true"]
        for name, entry in servers.items():
            if ("mcp_servers", name) in tables:
                continue
            additions += [
                "[mcp_servers." + name + "]",
                "command = " + json.dumps(entry["command"]),
                "args = " + json.dumps(entry["args"]),
            ]
        if additions:
            text = (
                text.rstrip()
                + "\n\n# project-context:mcp:start\n"
                + "\n".join(additions)
                + "\n# project-context:mcp:end\n"
            )
    write(path, text)


def configure_client(client, profile, home, binary, selected, journal, unlink=False):
    """Hooks, MCP, extraction permissions, security settings and doc limit in one client folder."""
    config = hook_config(client, home)
    command = hook_command(binary, client)
    # Task 0: Claude onFailure applies to PreToolUse only; both clients take a Stop timeout.
    fields = {"Stop": {"timeout": 360}}
    if client == "claude-code":
        fields["PreToolUse"] = {"onFailure": "block"}
    mutate_hooks(config, command, client_contract(client)["events"], unlink, fields)
    native_registrations(client, profile, home, binary, selected, unlink, journal)
    extraction_permissions(client, home, journal, unlink)
    security_settings(client, home, journal, unlink)
    codex_doc_limit(client, home, unlink)


SPACE_SELECT, SPACE_ENV, SPACE_PROFILES = "space-select", "space-env", "space-profiles"
SPACE_DEFAULT = "space-default"
# Codex refuses a config that defines [permissions] profiles without default_permissions;
# the main config then names the built-in profile matching Codex's usual workspace-write.
MAIN_DEFAULT_PROFILE = ":workspace"
# Journal keys of a space per client; the cabinet key (second) marks the client as present.
SPACE_PARTS = {
    "claude-code": ("company_claude", "claude_cabinet"),
    "codex": ("company_codex", "codex_cabinet", "codex_mode", "profile_lines"),
}


def codex_profiles_supported(codex_home, name, root):
    """Ask the installed Codex to apply the profile once; any refusal selects the fallback."""
    executable = shutil.which("codex")
    if executable is None:
        return True  # nothing installed to refuse it; the health check re-tests later
    try:
        result = subprocess.run(
            [executable, "sandbox", "-P", name, "-C", str(root), "--", "/usr/bin/true"],
            env=dict(os.environ, CODEX_HOME=str(codex_home)),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _read(path):
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _note_created(path, state):
    created = state.setdefault("created_files", [])
    if not path.exists() and str(path) not in created:
        created.append(str(path))


def _drop_created(path, state):
    """Delete a file this installer created, now that nothing is left in it."""
    created = state.get("created_files", [])
    if str(path) not in created:
        return False
    created.remove(str(path))
    if path.exists():
        path.unlink()
    try:
        path.parent.rmdir()  # succeeds only when the folder is empty
    except OSError:
        pass
    return True


def _owned_write(path, text, state):
    """write(), without a backup copy of a file this installer created itself."""
    write(path, text, backup=str(path) not in state.get("created_files", []))


def managed_lines(path, label, lines, state, unlink=False, top=False):
    """Own a `# project-context:<label>` block of TOML or shell lines in path.

    top=True puts the block first, where TOML root keys must sit (before any [table]).
    The user's text is never reformatted: the separator added before an appended block is
    journaled, so removal gives back the exact bytes the user had.
    """
    if not path.exists() and (unlink or not lines):
        return
    if not unlink:
        _note_created(path, state)
    separators = state.setdefault("separators", {})
    text = remove_toml_block(_read(path), label, separators.pop(label, ""))
    if not unlink and lines:
        managed = (
            "# project-context:" + label + ":start\n"
            + "\n".join(lines)
            + "\n# project-context:" + label + ":end\n"
        )
        if top:
            text = managed + text
        else:
            separator = "" if not text else ("\n" if text.endswith("\n") else "\n\n")
            if separator:
                separators[label] = separator
            text = text + separator + managed
    if not separators:
        state.pop("separators", None)
    if not text.strip() and _drop_created(path, state):
        return
    _owned_write(path, text, state)


def user_unset(text, lines):
    """Drop `key = value` lines whose key, or its table, the user already defined."""
    tables, keys, _ = toml_paths(text)
    kept = []
    for line in lines:
        key = _toml_key_path(line.split("=", 1)[0])
        if key in keys or (len(key) > 1 and key[:-1] in tables):
            continue
        kept.append(line)
    return kept


def claude_wall(path, wall, state, unlink=False, directories=None):
    """Own the wall entries of a Claude settings file, regenerated on every run.

    Everything lives under "permissions": the two block* values, deny rules and
    additionalDirectories (never at the top level of settings.json).
    """
    if unlink and not path.exists():
        return
    if not unlink:
        _note_created(path, state)
    data = load(path)
    values = state.setdefault("values", {})
    # Drop last run's list entries first so removed spaces leave every deny list.
    for section in ("deny", "additionalDirectories"):
        _own_settings_list(data, section, [], state.setdefault(section, []), state, True)
    if unlink:
        permissions = data.get("permissions")
        if isinstance(permissions, dict):
            for key in list(values):
                _own_value(permissions, key, None, values, key, True)
            _prune_container(data, "permissions", "permissions", state)
        if data or not _drop_created(path, state):
            _owned_write(path, json.dumps(data, indent=2) + "\n", state)
        return
    permissions = _claim_container(data, "permissions", dict, "permissions", state)
    for key, value in sorted(wall["values"].items()):
        _own_value(permissions, key, value, values, key)
    _own_settings_list(data, "deny", wall["deny"], state["deny"], state)
    if directories:
        _own_settings_list(
            data, "additionalDirectories", directories, state["additionalDirectories"], state
        )
    _owned_write(path, json.dumps(data, indent=2) + "\n", state)


def sync_links(pairs, owned, unlink=False, profile=None):
    """Create missing links (recording them), or remove links that still point where we left them.

    Separate from main()'s link loop on purpose: cabinets have no backups. An owned link whose
    source is gone is moved aside under the profile like main()'s stale links (never deleted);
    returns those moves.
    """
    moved = []
    if not unlink and profile is not None:
        moved = prune_stale_links(stale_owned_links(owned), profile, owned, {})
    for dest, source in pairs:
        if unlink:
            if (
                owned.get(str(dest)) == str(source)
                and dest.is_symlink()
                and dest.resolve() == source.resolve()
            ):
                dest.unlink()
            owned.pop(str(dest), None)
        elif not dest.exists() and not dest.is_symlink():
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(source, target_is_directory=source.is_dir())
            owned[str(dest)] = str(source)
    return moved


def _unsafe_reason(path):
    """Why path cannot be written into a wall, or None (space_layout.unsafe_reason)."""
    return space_layout().unsafe_reason(path)


def _space_walls(space, listed, walled, personal, profile):
    """Every wall of a space, or (None, reason) when its own paths cannot be written.

    listed, walled and personal arrive with unsafe paths already left out
    (space_layout.wall_inputs), so a failure here is about this space's own root or a
    toolchain read path.
    """
    layout = space_layout()
    try:
        for path in (space["root"], str(profile)):
            reason = _unsafe_reason(path)
            if reason:
                raise ValueError(reason)
        walls = {
            "claude": layout.claude_wall(space, listed, walled, personal),
            "profile": layout.codex_profile(space, listed, profile, walled, personal),
            "profiles": layout.codex_selection(space, True),
            "fallback": layout.codex_selection(space, False),
        }
        json.dumps(walls, ensure_ascii=False).encode("utf-8")
    except ValueError as exc:
        return None, str(exc)
    return walls, None


def _claude_cabinet(space, walls, profile, binary, selected, state, unlink, capabilities):
    layout = space_layout()
    home = layout.cabinet("claude-code", profile, space["id"])
    links = state.setdefault("links", {})
    if unlink:
        # Wall first, then the shared settings, so created containers prune cleanly.
        claude_wall(home / "settings.json", {}, state.setdefault("wall", {}), True)
        if home.exists():
            configure_client("claude-code", profile, home, binary, selected, state, True)
        sync_links([(Path(d), Path(s)) for d, s in list(links.items())], links, True)
        return
    pairs = bindings("claude-code", profile, home)
    pairs += upstream_bindings("claude-code", profile, capabilities or {}, home)
    pairs.append((home / "CLAUDE.md", ROOT / "home/CLAUDE.md"))
    for dest, aside in sync_links(pairs, links, profile=profile):
        print("Moved aside stale owned link: " + str(dest) + " -> " + str(aside))
    configure_client("claude-code", profile, home, binary, selected, state, False)
    if walls is not None:
        wall_state = state.setdefault("wall", {})
        claude_wall(home / "settings.json", walls["claude"], wall_state, False, [space["root"]])


def _profile_clash(text, name):
    """True when text already defines the permissions.<name> table (header, even empty,
    dotted keys, or an inline `permissions = {...}`): emitting it again breaks the TOML."""
    tables, keys, _ = toml_paths(text)
    if ("permissions",) in keys:
        return True
    return any(path[:2] == ("permissions", name) for path in tables | keys)


def _clash_note(space, path, name):
    return (
        "space " + space["id"] + ": " + str(path) + " already defines permissions." + name
        + "; the generated profile was not added there (yours is used as written)"
    )


def _codex_cabinet(space, walls, profile, binary, selected, state, unlink):
    """Configure the Codex cabinet; with walls, write the profile and probe it.

    Returns (mode or None, notes).
    """
    layout = space_layout()
    home = layout.cabinet("codex", profile, space["id"])
    config = home / "config.toml"
    if unlink:
        for label in (SPACE_SELECT, SPACE_PROFILES):
            managed_lines(config, label, [], state, True)
        if home.exists():
            configure_client("codex", profile, home, binary, selected, state, True)
            block(home / "AGENTS.md", rules_router(), True)
        return None, []
    configure_client("codex", profile, home, binary, selected, state, False)
    block(home / "AGENTS.md", rules_router())
    if walls is None:
        return None, []
    name = layout.codex_profile_name(space["id"])
    notes = []
    if _profile_clash(remove_toml_block(_read(config), SPACE_PROFILES), name):
        managed_lines(config, SPACE_PROFILES, [], state, True)
        notes.append(_clash_note(space, config, name))
    else:
        managed_lines(config, SPACE_PROFILES, walls["profile"], state)
    if codex_profiles_supported(home, name, Path(space["root"])):
        return "profiles", notes
    managed_lines(config, SPACE_PROFILES, [], state, True)
    return "workspace-write", notes


def _selection_conflicts(text, profiles):
    """User root keys of the other Codex mode in text.

    Codex ignores default_permissions whenever sandbox_mode is set, so a loaded config must
    never hold both a profile selection and sandbox_mode / sandbox_workspace_write.
    """
    tables, keys, _ = toml_paths(text)
    if not profiles:
        return ["default_permissions"] if ("default_permissions",) in keys else []
    found = ["sandbox_mode"] if ("sandbox_mode",) in keys else []
    if ("sandbox_workspace_write",) in tables | keys:
        found.append("sandbox_workspace_write")
    return found


def _codex_select(space, walls, mode, targets, main_config):
    """Write the space-select block (first, at root) into each (path, state) target.

    A state of None marks a symlinked target: read for conflicts, never written. A user
    key of the other mode in any target wins: nothing is selected and it is reported, as
    is a user value that overrides the wall.
    """
    layout = space_layout()
    profiles = mode == "profiles"
    name = layout.codex_profile_name(space["id"])
    lines = walls["profiles" if profiles else "fallback"]
    prefix = "space " + space["id"] + ": "
    conflicts, notes = [], []
    for path, _ in targets:
        text = remove_toml_block(_read(path), SPACE_SELECT)
        conflicts += [(path, key) for key in _selection_conflicts(text, profiles)]
        lines = user_unset(text, lines)
        pairs = layout.text_pairs(text)
        if profiles and pairs.get("default_permissions", name) != name:
            notes.append(
                prefix + str(path) + " sets default_permissions = "
                + json.dumps(pairs["default_permissions"])
                + ", so Codex there uses that profile instead of the " + name + " wall"
            )
        if not profiles and pairs.get("sandbox_mode", "workspace-write") != "workspace-write":
            notes.append(
                prefix + str(path) + " sets sandbox_mode = " + json.dumps(pairs["sandbox_mode"])
                + ", which overrides the workspace-write wall"
            )
    if conflicts:
        lines = []
    for path, owned in targets:
        if owned is None:
            if lines:
                notes.append(
                    prefix + str(path) + " is a symlink, so it was left alone; "
                    "add by hand at its top: " + "; ".join(lines)
                )
            continue
        managed_lines(path, SPACE_SELECT, lines, owned, top=True)
    notes += [
        prefix + str(path) + " sets " + key + ", which excludes the "
        + ("permission profile" if profiles else "workspace-write fallback")
        + "; the space's Codex selection was not written there or in its cabinet "
        "(your key is kept; the hook wall guard still applies)"
        for path, key in conflicts
    ]
    if profiles:
        try:
            main_text = remove_toml_block(_read(main_config), SPACE_PROFILES)
        except ValueError:
            main_text = ""  # reported once by the main-config step
        notes += [
            prefix + str(main_config) + " sets " + key + ": Codex started in " + space["root"]
            + " without the space's CODEX_HOME ignores default_permissions"
            for key in _selection_conflicts(main_text, True)
        ]
    return notes


def _envrc_changed_note(space):
    root = Path(space["root"])
    return (
        "space " + space["id"] + ": " + str(root / ".envrc") + " changed; direnv ignores it "
        "until you run: direnv allow " + shlex.quote(space["root"])
    )


def _space_notes(space, profile, clients, mode, envrc_changed):
    layout = space_layout()
    notes = []
    if "codex" in clients:
        if mode == "profiles":
            notes.append(
                "space " + space["id"] + ": Codex permission profile "
                + layout.codex_profile_name(space["id"])
            )
        elif mode == "workspace-write":
            notes.append(
                "space " + space["id"] + ": Codex refused permission profiles; using "
                "sandbox_mode = workspace-write, which walls writes only: Codex in this space "
                "can still read other companies' folders (record this in docs/KNOWN_ISSUES.md)"
            )
        notes.append(
            "space " + space["id"] + ": Codex trusts hooks per config folder; review them once "
            "with CODEX_HOME=" + str(layout.cabinet("codex", profile, space["id"]))
        )
    if envrc_changed:
        notes.append(_envrc_changed_note(space))
    if shutil.which("direnv"):
        if not envrc_changed:
            notes.append(
                "space " + space["id"] + ": if not done yet, run once: direnv allow "
                + shlex.quote(space["root"])
            )
    else:
        notes.append(
            "space " + space["id"] + ": direnv not found; in each new shell run: "
            + layout.shell_alternative(space, profile)
        )
    return notes


def _space_entries(
    space, listed, walled, personal, profile, clients, binary, selected, state, unlink,
    capabilities,
):
    """Add (or with unlink remove) one space's entries for the selected clients.

    Writes in the company folder happen only while it exists (removal never creates
    anything) and never through a symlinked target file or folder.
    """
    layout = space_layout()
    prefix = "space " + space["id"] + ": "
    root = Path(space["root"])
    touch = root.is_dir()
    linked = _linked_company_files(root) if touch else set()
    problem = _space_problem(space, profile, clients, touch, linked)
    if problem:
        return [prefix + problem + "; nothing in this space was changed"]
    notes = []
    if not touch:
        # Gone (moved or deleted): its company files are out of reach; forget them.
        for key, _ in COMPANY_FILES:
            state.pop(key, None)
        notes.append(prefix + str(root) + " no longer exists; nothing was written there")
    elif unlink:
        notes += [
            prefix + str(root / relative) + " is a symlink, so it was left alone; remove "
            "the space's entries from it by hand if you added them"
            for key, relative in COMPANY_FILES
            if key in linked and key in state
        ]
    walls = None
    if not unlink:
        walls, reason = _space_walls(space, listed, walled, personal, profile)
        if walls is None:
            notes.append(
                prefix + "native walls not written: " + reason
                + (
                    "; its previous walls stay in place"
                    if state.get("walls_written")
                    else "; it has no native walls yet"
                )
                + " (the hook wall guard still applies)"
            )
        else:
            state["walls_written"] = True
    if "claude-code" in clients:
        settings = root / ".claude/settings.json"
        if "company_claude" in linked:
            if walls is not None:
                cabinet = layout.cabinet("claude-code", profile, space["id"]) / "settings.json"
                notes.append(
                    prefix + str(settings) + " is a symlink, so it was left alone; add by hand "
                    'under "permissions": blockReadsOutsideWorkingDirectories and '
                    "blockWritesOutsideWorkingDirectories set to true, plus the deny rules "
                    "listed in " + str(cabinet)
                )
        elif touch and (unlink or walls is not None):
            wall = {} if unlink else walls["claude"]
            claude_wall(settings, wall, state.setdefault("company_claude", {}), unlink)
        _claude_cabinet(
            space, walls, profile, binary, selected,
            state.setdefault("claude_cabinet", {}), unlink, capabilities,
        )
    mode = state.get("codex_mode")
    if "codex" in clients:
        cabinet_state = state.setdefault("codex_cabinet", {})
        probed, cabinet_notes = _codex_cabinet(
            space, walls, profile, binary, selected, cabinet_state, unlink
        )
        notes += cabinet_notes
        select = root / ".codex/config.toml"
        writable = touch and "company_codex" not in linked
        if unlink:
            if writable:
                managed_lines(select, SPACE_SELECT, [], state.get("company_codex", {}), True)
        elif walls is not None:
            mode = state["codex_mode"] = probed
            if mode == "profiles":
                state["profile_lines"] = walls["profile"]
            else:
                state.pop("profile_lines", None)
            config = layout.cabinet("codex", profile, space["id"]) / "config.toml"
            targets = [(config, cabinet_state)]
            if touch:
                company = state.setdefault("company_codex", {}) if writable else None
                targets.append((select, company))
            main_config = client_home("codex", profile) / "config.toml"
            notes += _codex_select(space, walls, mode, targets, main_config)
    if unlink:
        for client in clients:
            for key in SPACE_PARTS[client]:
                state.pop(key, None)
    # The .envrc points only at cabinets that exist, never at an empty client folder.
    active = [client for client in SPACE_PARTS if SPACE_PARTS[client][1] in state]
    exports = tuple("export " + layout.CLIENT_HOMES[client][0] + "=" for client in active)
    envrc = root / ".envrc"
    lines = [line for line in layout.envrc_lines(space, profile) if line.startswith(exports)]
    changed = False
    if touch and "envrc" in linked:
        if lines and not unlink:
            notes.append(
                prefix + str(envrc) + " is a symlink, so it was left alone; add by hand: "
                + "; ".join(lines)
            )
    elif touch:
        before = _read(envrc)
        managed_lines(envrc, SPACE_ENV, lines, state.setdefault("envrc", {}), not active)
        changed = bool(active) and _read(envrc) != before
    if not active:
        state.pop("envrc", None)
    if unlink:
        return notes + ([_envrc_changed_note(space)] if changed else [])
    return notes + _space_notes(space, profile, clients, mode, changed)


COMPANY_FILES = (
    ("company_claude", ".claude/settings.json"),
    ("company_codex", ".codex/config.toml"),
    ("envrc", ".envrc"),
)


def _linked_company_files(root):
    """Company target files that are symlinks, or sit in a symlinked folder (dotfiles)."""
    linked = set()
    for key, relative in COMPANY_FILES:
        path = root / relative
        if path.is_symlink() or (path.parent != root and path.parent.is_symlink()):
            linked.add(key)
    return linked


def _settings_problem(path):
    """Why a Claude settings file cannot be merged safely, or None (missing is fine)."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        return str(path) + " is not valid JSON (" + str(exc) + ")"
    if not isinstance(data, dict):
        return str(path) + " is not a JSON object"
    permissions = data.get("permissions", {})
    if not isinstance(permissions, dict):
        return str(path) + ': "permissions" is not an object'
    for key in ("deny", "additionalDirectories", "allow"):
        if not isinstance(permissions.get(key, []), list):
            return str(path) + ': "permissions.' + key + '" is not a list'
    return None


def _text_problem(path, labels):
    """Why a managed text file cannot be updated safely, or None."""
    try:
        text = _read(path)
        for label in labels:
            remove_toml_block(text, label)
    except ValueError as exc:  # undecodable text or a broken managed block
        return str(path) + ": " + str(exc)
    return None


def _space_problem(space, profile, clients, touch, linked):
    """The first reason this space's files cannot be updated safely, or None."""
    layout = space_layout()
    root = Path(space["root"])
    checks = []
    if "claude-code" in clients:
        if touch and "company_claude" not in linked:
            checks.append(lambda: _settings_problem(root / ".claude/settings.json"))
        cabinet = layout.cabinet("claude-code", profile, space["id"])
        checks.append(lambda: _settings_problem(cabinet / "settings.json"))
    if "codex" in clients:
        if touch and "company_codex" not in linked:
            checks.append(lambda: _text_problem(root / ".codex/config.toml", [SPACE_SELECT]))
        config = layout.cabinet("codex", profile, space["id"]) / "config.toml"
        checks.append(lambda: _text_problem(config, [SPACE_SELECT, SPACE_PROFILES]))
    if touch and "envrc" not in linked:
        checks.append(lambda: _text_problem(root / ".envrc", [SPACE_ENV]))
    for check in checks:
        try:
            problem = check()
        except OSError as exc:
            problem = str(exc)
        if problem:
            return problem
    return None


SPACE_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError)


def _guarded_space(space_id, *args):
    """_space_entries, with a bad space reported instead of failing the whole install."""
    try:
        return _space_entries(*args)
    except SPACE_ERRORS as exc:
        return ["space " + space_id + ": not fully configured: " + repr(exc)]


def configure_spaces(profile, clients, binary, selected, journal, unlink=False, capabilities=None):
    """Generate each company's walls, Codex profile, .envrc and cabinets (spec §4.4-4.5).

    Regenerated from the space list on every run. Everything is owned and journaled under
    journal["spaces"]; --unlink, or a removed marker, takes it away again. Returns the
    messages to print (UTF-8 safe).
    """
    owned = journal.get("spaces", {})
    listed, safe_listed, safe_walled, safe_personal, unsafe = [], [], [], [], {}
    if not unlink:
        # Other spaces, walled folders and every personal location (review 9, I1); one
        # unsafe path is left out of the deny entries and never freezes every space.
        found = _wall_inputs(profile)
        listed, safe_listed, safe_walled, safe_personal, unsafe = found
    companies = [space for space in listed if space["kind"] == "company"]
    if not companies and not owned:
        return []
    owned = journal.setdefault("spaces", {})
    current = set(space["id"] for space in companies)
    notes = []
    notes += [
        "spaces: left out of every space wall: " + path + " (" + unsafe[path] + "); Claude's "
        "blockReads/blockWritesOutsideWorkingDirectories, Codex's \":root\" = \"deny\" and "
        "the hook wall guard still keep it out"
        for path in sorted(unsafe)
    ]
    for space_id in sorted(set(owned) - current):
        state = owned[space_id]
        notes += _guarded_space(
            space_id, state["space"], [], [], [], profile, clients, binary, selected, state,
            True, capabilities,
        )
        if not _has_parts(state):
            owned.pop(space_id)
    for space in companies:
        state = owned.setdefault(space["id"], {})
        notes += _follow_move(state, space)
        state["space"] = space
        notes += _guarded_space(
            space["id"], space, safe_listed, safe_walled, safe_personal, profile, clients,
            binary, selected, state, False, capabilities,
        )
        if not _has_parts(state):
            owned.pop(space["id"])
    if "codex" in clients:
        main_config = client_home("codex", profile) / "config.toml"
        try:
            notes += _main_profiles(main_config, companies, owned, journal, unlink)
        except SPACE_ERRORS as exc:
            notes.append("spaces: " + str(main_config) + " not updated: " + str(exc))
    if not owned:
        journal.pop("spaces", None)
    return _printable(notes)


def _printable(notes):
    return [note.encode("utf-8", "backslashreplace").decode("utf-8") for note in notes]


def _has_parts(state):
    return any(parts[1] in state for parts in SPACE_PARTS.values())


def _work_root(profile):
    """The work root this profile uses (the environment counts for the real home)."""
    layout = space_layout()
    environ = layout.profile_environ(profile, os.environ)
    return layout.work_root(profile / layout.STATE_DIR, profile, environ)


def _work_survey(profile):
    """survey() of the work root this profile uses."""
    return space_layout().survey(_work_root(profile))


def _wall_inputs(profile):
    """space_layout.wall_inputs for this profile's work root and registry."""
    layout = space_layout()
    registry = profile / layout.REGISTRY_DIR / layout.REGISTRY_NAME
    return layout.wall_inputs(_work_root(profile), registry, profile)


def _rekey(value, old, new):
    if isinstance(value, dict):
        return dict((key, _rekey(item, old, new)) for key, item in value.items())
    if isinstance(value, list):
        return [_rekey(item, old, new) for item in value]
    if isinstance(value, str) and (value == old or value.startswith(old + "/")):
        return new + value[len(old):]
    return value


def _follow_move(state, space):
    """A space whose folder moved keeps owning the company files that moved with it."""
    previous = state.get("space")
    if not previous or previous["root"] == space["root"]:
        return []
    old = previous["root"]
    if os.path.lexists(old):
        for key, _ in COMPANY_FILES:
            state.pop(key, None)
        return [
            "space " + space["id"] + ": moved from " + old + " to " + space["root"] + ", but "
            + old + " still exists; the space's entries there were left as they were"
        ]
    for key, _ in COMPANY_FILES:
        if key in state:
            state[key] = _rekey(state[key], old, space["root"])
    return []


def _main_profiles(main_config, companies, owned, journal, unlink):
    """The space-profiles block of the main Codex config, built from journaled profiles."""
    layout = space_layout()
    user_text = remove_toml_block(_read(main_config), SPACE_PROFILES)
    lines, notes = [], []
    for space in companies:
        state = owned.get(space["id"], {})
        if state.get("codex_mode") != "profiles" or not state.get("profile_lines"):
            continue
        name = layout.codex_profile_name(space["id"])
        if _profile_clash(user_text, name):
            notes.append(_clash_note(space, main_config, name))
            continue
        lines += state["profile_lines"] + [""]
    main_state = journal.setdefault("main_codex", {})
    managed_lines(main_config, SPACE_PROFILES, lines[:-1], main_state, unlink)
    user_text = remove_toml_block(user_text, SPACE_DEFAULT)
    default = [] if ("default_permissions",) in toml_paths(user_text)[1] or not lines else [
        "default_permissions = " + json.dumps(MAIN_DEFAULT_PROFILE)
    ]
    managed_lines(main_config, SPACE_DEFAULT, default, main_state, unlink, top=True)
    if not any(main_state.values()):
        journal.pop("main_codex", None)
    return notes


def preview_spaces(profile, journal, unlink=False):
    """--spaces-only with --dry-run or --check: say what would change, write nothing."""
    owned = journal.get("spaces", {})
    companies = [] if unlink else [
        space for space in _work_survey(profile).spaces if space["kind"] == "company"
    ]
    current = set(space["id"] for space in companies)
    notes = [
        "would configure space " + space["id"] + " (" + space["root"] + ")"
        for space in companies
    ]
    notes += [
        "would remove space " + space_id + " (" + owned[space_id].get("space", {}).get("root", "?")
        + ")"
        for space_id in sorted(set(owned) - current)
    ]
    return _printable(notes or ["spaces: nothing to change"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--client", choices=["both", "claude-code", "codex"], default="both"
    )
    parser.add_argument("--profile-root", type=Path, default=Path.home())
    parser.add_argument("--runtime-command", type=Path)
    parser.add_argument("--capability-root", type=Path, default=Path.home())
    parser.add_argument(
        "--mcp",
        choices=["playwright", "firecrawl", "chrome-devtools", "browsermcp"],
        action="append",
        default=[],
    )
    parser.add_argument("--install-runtime", action="store_true")
    parser.add_argument("--install-capabilities", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--unlink", action="store_true")
    parser.add_argument("--spaces-only", action="store_true")
    parser.add_argument(
        "--rehearse",
        action="store_true",
        help=(
            "practice install in a temp HOME, then unlink and check for residue. Not covered:"
            " spaces (walls, .envrc, cabinets) and the refusal to add skills inside a"
            " symlinked skills folder (a read-only --check of the real profile reports it)"
        ),
    )
    args = parser.parse_args(argv)
    if args.rehearse:
        for flag in ("unlink", "check", "dry_run", "spaces_only"):
            if getattr(args, flag):
                parser.error("--rehearse cannot be combined with --" + flag.replace("_", "-"))
        return rehearse(args)
    profile = args.profile_root.expanduser().resolve()
    binary = (
        (args.runtime_command or profile / ".local/bin/project-context")
        .expanduser()
        .absolute()
    )
    clients = ["claude-code", "codex"] if args.client == "both" else [args.client]
    journal_path = profile / JOURNAL_NAME
    journal = load(journal_path)
    if args.spaces_only:
        if args.dry_run or args.check:
            for note in preview_spaces(profile, journal, args.unlink):
                print(note)
            return 0
        try:
            found = locate_capabilities(args.capability_root)
        except FileNotFoundError:
            found = {}
        try:
            notes = configure_spaces(
                profile, clients, binary, journal.get("selected_mcp", []), journal, args.unlink,
                found,
            )
            for note in notes:
                print(note)
        finally:
            # Whatever was written is journaled, so --unlink can always take it away.
            if not args.unlink or journal_path.exists():
                write(journal_path, json.dumps(journal, indent=2) + "\n")
        return 0
    owned_links = journal.setdefault("links", {})
    if not args.unlink:
        journal["owner"] = OWNER
        journal["installer"] = str(Path(__file__).resolve())
    hook_journal = journal.setdefault("hooks", {})
    capabilities = {}
    capability_errors = []
    if not args.unlink:
        try:
            capabilities = locate_capabilities(args.capability_root)
        except FileNotFoundError as exc:
            capability_errors.append(str(exc))
    all_bindings = {
        client: bindings(client, profile)
        + upstream_bindings(client, profile, capabilities)
        for client in clients
    }
    if args.unlink:
        for client in clients:
            prefix = link_prefix(client, profile)
            known = {str(dest) for dest, _ in all_bindings[client]}
            for dest, source in owned_links.items():
                if str(dest).startswith(str(prefix) + "/") and dest not in known:
                    all_bindings[client].append((Path(dest), Path(source)))
    selected_mcp = args.mcp or journal.get("selected_mcp", [])
    journal["selected_mcp"] = selected_mcp
    backups = journal.setdefault("backups", {})
    errors = (
        list(capability_errors) if args.check or not args.install_capabilities else []
    )
    if capability_errors and args.install_capabilities:
        for dependency in ("git", "node", "pnpm"):
            if not shutil.which(dependency):
                errors.append(
                    "Missing external capability installation prerequisite: "
                    + dependency
                )
    if not args.unlink:
        for dependency, minimum in (("node", 22), ("pnpm", 10)):
            if not shutil.which(dependency):
                errors.append("Missing upstream runtime dependency: " + dependency)
                continue
            result = subprocess.run(
                [dependency, "--version"], capture_output=True, text=True, check=False
            )
            version = re.search(r"\d+", result.stdout)
            if result.returncode or not version or int(version.group()) < minimum:
                errors.append(dependency + " must be >= " + str(minimum))
    # Preflight ALL selected targets before any activation.
    for client in clients:
        executable = "claude" if client == "claude-code" else "codex"
        if not args.unlink and not shutil.which(executable):
            errors.append("Required client is missing from PATH: " + executable)
        for dest, source in all_bindings[client]:
            if dest.exists() and dest.resolve() == source.resolve():
                continue
            if dest.parent.is_symlink() and not dest.exists():
                errors.append(
                    "Refusing to write inside symlinked skills directory: "
                    + str(dest.parent)
                )
                continue
            if dest.exists() or dest.is_symlink():
                errors.append("Collision; preserved existing path: " + str(dest))
        config = hook_config(client, client_home(client, profile))
        try:
            existing = load(config)
            if not isinstance(existing, dict) or not isinstance(
                existing.get("hooks", {}), dict
            ):
                raise TypeError("Expected object configuration and hooks map")
            for groups in existing.get("hooks", {}).values():
                if not isinstance(groups, list) or any(
                    not isinstance(group, dict)
                    or not isinstance(group.get("hooks", []), list)
                    for group in groups
                ):
                    raise ValueError("Expected hook arrays with hook objects")
        except (ValueError, TypeError, OSError) as exc:
            errors.append("Invalid existing configuration: " + str(exc))
        instructions = instructions_file(client, client_home(client, profile))
        if instructions.exists():
            text = instructions.read_text()
            if (
                (START in text) != (END in text)
                or text.count(START) > 1
                or text.count(END) > 1
            ):
                errors.append(
                    "Malformed managed instruction block: " + str(instructions)
                )
    if not args.unlink and not os.access(binary, os.X_OK):
        if args.install_runtime and not args.check:
            if not shutil.which("uv"):
                errors.append("uv is required to install Python >=3.11 runtime")
        else:
            errors.append(
                "Runtime executable missing: " + str(binary) + "; use --install-runtime"
            )
    manifest = capability_manifest()
    ids = [item["id"] for item in manifest.get("capabilities", [])]
    if len(ids) != len(set(ids)):
        errors.append("Duplicate capability IDs in canonical manifest")
    for item in manifest.get("capabilities", []):
        if any(
            client not in item.get("clients", {}) for client in ("claude-code", "codex")
        ):
            errors.append("Missing client binding: " + item["id"])
        if not (ROOT / item["source"]).exists():
            errors.append("Missing canonical capability: " + item["id"])
    stale_links = (
        []
        if args.unlink
        else stale_owned_links(owned_links, [link_prefix(c, profile) for c in clients])
    )
    for message in errors:
        print(message, file=sys.stderr)
    if args.check or args.dry_run:
        for dest in stale_links:
            print("Stale owned link (source removed; install moves it aside): " + str(dest))
    if args.check:
        groups = clients + ["shared"]
        failed = journal.get("manifest_error")
        for group, kind in sorted((failed if isinstance(failed, dict) else {}).items()):
            if group in groups or group == "all":
                print(
                    "Manifest error (" + group + "): " + str(kind)
                    + "; drift for it is unknown until the installer runs again"
                )
        for item in manifest_drift(journal, groups):
            print("Drift (" + item["drift"] + "): " + item["path"])
    for client in clients:
        print(
            client
            + ": "
            + (
                "remove owned bindings"
                if args.unlink
                else "configure canonical rules, skills, lifecycle hooks"
            )
        )
    if not args.unlink or args.client == "both":
        if sys.platform != "darwin":
            print("launch agent: skipped (macOS only)")
        else:
            print(
                "launch agent: "
                + ("remove " if args.unlink else "daily health check ")
                + LAUNCH_LABEL
            )
    print(
        "Codex hooks require supported client review/trust and features.hooks enablement; trust state is never written by this installer."
    )
    print(
        "Shared bindings configured; live lifecycle trust and capability execution must pass acceptance before parity is complete."
    )
    if not shutil.which("gitleaks"):
        print(
            "Optional: install gitleaks for wider secret detection in the tool guard "
            "(brew install gitleaks)."
        )
    if args.check or args.dry_run:
        return 1 if errors else 0
    if errors and not args.unlink:
        return 1
    if args.install_runtime and not args.unlink:
        package = ROOT / "packages/project_context"
        subprocess.run(
            [
                "uv",
                "tool",
                "install",
                "--python",
                "3.13",
                "--editable",
                "--force",
                str(package) + "[mcp]",
            ],
            check=True,
            env=dict(os.environ, UV_TOOL_BIN_DIR=str(binary.parent)),
        )
        if not os.access(binary, os.X_OK):
            print(
                "Runtime install did not produce executable: " + str(binary),
                file=sys.stderr,
            )
            return 1
    if capability_errors and args.install_capabilities and not args.unlink:
        install_capabilities(args.capability_root)
        capabilities = locate_capabilities(args.capability_root)
        for client in clients:
            for dest, source in upstream_bindings(client, profile, capabilities):
                if dest.exists() and not (
                    dest.is_symlink() and dest.resolve() == source.resolve()
                ):
                    print(
                        "New external skill collision; preserved: " + str(dest),
                        file=sys.stderr,
                    )
                    return 1
            all_bindings[client] = bindings(client, profile) + upstream_bindings(
                client, profile, capabilities
            )
    for dest, aside in prune_stale_links(stale_links, profile, owned_links, backups):
        print("Moved aside stale owned link: " + str(dest) + " -> " + str(aside))
    for client in clients:
        for dest, source in all_bindings[client]:
            if args.unlink:
                if (
                    owned_links.get(str(dest)) == str(source)
                    and dest.is_symlink()
                    and dest.resolve() == source.resolve()
                ):
                    dest.unlink()
                    owned_links.pop(str(dest), None)
                    if str(dest) in backups:
                        shutil.move(backups.pop(str(dest)), str(dest))
            elif not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.symlink_to(source, target_is_directory=True)
                owned_links[str(dest)] = str(source)
        instructions = instructions_file(client, client_home(client, profile))
        # Existing canonical Claude router symlink is already authoritative; never modify its target.
        if not (
            instructions.is_symlink()
            and instructions.resolve() == ROOT / "home/CLAUDE.md"
        ):
            block(instructions, rules_router(), args.unlink)
        home = client_home(client, profile)
        configure_client(client, profile, home, binary, selected_mcp, journal, args.unlink)
        # Paths, the command this installer wrote and event names only; never config values.
        if args.unlink:
            hook_journal.pop(client, None)
        else:
            hook_journal[client] = {
                "config": str(hook_config(client, home)),
                "command": hook_command(binary, client),
                "events": list(client_contract(client)["events"]),
            }
    # Shared by both clients: a partial unlink keeps it. Journaled before the manifest step;
    # loaded only after the final journal write below.
    pending_launch = None
    if not args.unlink or args.client == "both":
        try:
            pending_launch = launch_agent(profile, binary, journal, args.unlink, selected_mcp)
        except (OSError, ValueError) as exc:  # the rest of the install must still complete
            print("LaunchAgent not configured: " + type(exc).__name__, file=sys.stderr)
    try:
        for note in configure_spaces(
            profile, clients, binary, selected_mcp, journal, args.unlink, capabilities
        ):
            print(note)
    finally:
        # After every write (spaces included), so a normal reinstall records no drift.
        try:
            update_manifest(
                journal, profile, clients, all_bindings, args.unlink, args.client == "both"
            )
        except Exception as exc:  # nothing here may skip the journal write below
            journal.pop("manifest", None)
            journal["manifest_error"] = {"all": type(exc).__name__}
            print("Checksum manifest not updated: " + type(exc).__name__, file=sys.stderr)
        # Whatever was written is journaled, so --unlink can always take it away.
        if not args.unlink or journal_path.exists():
            write(journal_path, json.dumps(journal, indent=2) + "\n")
    if pending_launch is not None:
        try:
            load_launch_agent(profile, pending_launch)
        except OSError as exc:  # e.g. an unwritable launchctl stub; the install is done
            print("LaunchAgent not loaded: " + type(exc).__name__, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
