#!/usr/bin/env python3
"""Owned-entry-only dual-client configuration. No trust state is synthesized."""

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
START = "<!-- project-context:managed:start -->"
END = "<!-- project-context:managed:end -->"
OWNER = "project-context-environment"


def load(path):
    return json.loads(path.read_text()) if path.exists() else {}


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_text() == content:
        return
    if (
        path.exists()
        and not path.with_name(path.name + ".pre-project-context").exists()
    ):
        shutil.copy2(path, path.with_name(path.name + ".pre-project-context"))
    # Keep the replaced file's permissions: private configs (0600) must stay private.
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    temp = path.with_name(path.name + ".project-context-tmp")
    fd = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as handle:
        os.fchmod(handle.fileno(), mode)
        handle.write(content)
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


def bindings(client, profile):
    base = profile / (".claude" if client == "claude-code" else ".agents") / "skills"
    result = [
        (base / p.name, p)
        for p in sorted((ROOT / "home/skills").iterdir())
        if (p / "SKILL.md").is_file()
    ]
    if client == "claude-code":
        result += [
            (
                profile / ".claude" / name,
                ROOT / name if name == "templates" else ROOT / "home" / name,
            )
            for name in ("rules", "agents", "commands", "hooks", "templates")
        ]
    return result


def mutate_hooks(path, command, events, unlink=False):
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
                        {"type": "command", "command": command, "statusMessage": OWNER}
                    ]
                }
            )
        if not unlink and event in ("SessionStart", "PostToolUse"):
            governance = (
                "bash "
                + shlex.quote(str(ROOT / "home/hooks/client-governance.sh"))
                + " "
                + event
            )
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


def migratable(dest, source, client):
    if (
        client != "codex"
        or dest.name not in ("debug-helper", "explain-code", "test-writer")
        or dest.is_symlink()
        or not dest.is_dir()
    ):
        return False
    if {p.name for p in dest.iterdir()} != {"SKILL.md"}:
        return False
    digest = hashlib.sha256((dest / "SKILL.md").read_bytes()).hexdigest()
    reviewed = (
        client_contract(client).get("reviewed_skill_migrations", {}).get(dest.name)
    )
    return digest in (
        reviewed,
        hashlib.sha256((source / "SKILL.md").read_bytes()).hexdigest(),
    )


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


def locate_capabilities(profile):
    spec = importlib.util.spec_from_file_location(
        "external_capabilities", ROOT / "scripts/external-capabilities.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {
        name: module.locate(profile, name)
        for name in ("superpowers", "understand-anything", "ui-ux-pro-max")
    }


def upstream_bindings(client, profile, capabilities):
    base = profile / (".agents/skills" if client == "codex" else ".claude/skills")
    result = []
    for name, source in capabilities.items():
        if client == "claude-code":
            cache_name = (
                "superpowers-marketplace/superpowers"
                if name == "superpowers"
                else "understand-anything/understand-anything"
            )
            if list(
                (profile / ".claude/plugins/cache" / cache_name).glob(
                    "*/skills/*/SKILL.md"
                )
            ):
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
                (profile / ".codex/plugins/cache/openai-curated/superpowers").glob(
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


def remove_toml_block(text, label):
    start, end = (
        "# project-context:" + label + ":start",
        "# project-context:" + label + ":end",
    )
    if start in text:
        left, rest = text.split(start, 1)
        if end not in rest:
            raise ValueError("Malformed managed TOML block: " + label)
        _, right = rest.split(end, 1)
        return left + right.lstrip("\n")
    return text


def extraction_permissions(client, profile, journal, unlink=False):
    """Authorize only the three local extraction operations requested by the user."""
    tools = ("claim_extraction", "complete_extraction", "extraction_status")
    if client == "claude-code":
        path = profile / ".claude/settings.json"
        data = load(path)
        allow = data.setdefault("permissions", {}).setdefault("allow", [])
        owned = journal.setdefault("extraction_permissions", [])
        if unlink:
            allow[:] = [entry for entry in allow if entry not in owned]
            owned.clear()
        else:
            for tool in tools:
                entry = "mcp__project-context__" + tool
                if entry not in allow:
                    allow.append(entry)
                    owned.append(entry)
        write(path, json.dumps(data, indent=2) + "\n")
        return
    path = profile / ".codex/config.toml"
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


def native_registrations(client, profile, binary, selected, unlink=False, journal=None):
    definitions = load(ROOT / "config/clients/mcp.json")["servers"]
    servers = {"project-context": {"command": str(binary), "args": ["mcp"]}}
    servers.update({name: definitions[name] for name in selected})
    if client == "claude-code":
        path = profile / ".claude.json"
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
    path = profile / ".codex/config.toml"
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
    args = parser.parse_args(argv)
    profile = args.profile_root.expanduser().resolve()
    binary = (
        (args.runtime_command or profile / ".local/bin/project-context")
        .expanduser()
        .absolute()
    )
    clients = ["claude-code", "codex"] if args.client == "both" else [args.client]
    journal_path = profile / ".project-context-install.json"
    journal = load(journal_path)
    owned_links = journal.setdefault("links", {})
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
            prefix = profile / (".claude" if client == "claude-code" else ".agents")
            known = {str(dest) for dest, _ in all_bindings[client]}
            for dest, source in owned_links.items():
                if str(dest).startswith(str(prefix) + "/") and dest not in known:
                    all_bindings[client].append((Path(dest), Path(source)))
    migrations = []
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
                if migratable(dest, source, client):
                    migrations.append((dest, source))
                    continue
                errors.append("Collision; preserved existing path: " + str(dest))
        config = profile / (
            ".claude/settings.json" if client == "claude-code" else ".codex/hooks.json"
        )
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
        instructions = profile / (
            ".claude/CLAUDE.md" if client == "claude-code" else ".codex/AGENTS.md"
        )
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
    manifest = load(ROOT / "config/environment-capabilities.json")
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
    for message in errors:
        print(message, file=sys.stderr)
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
    print(
        "Codex hooks require supported client review/trust and features.hooks enablement; trust state is never written by this installer."
    )
    print(
        "Shared bindings configured; live lifecycle trust and capability execution must pass acceptance before parity is complete."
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
    for dest, source in migrations:
        stamp = str(time.time_ns())
        backup = profile / ".project-context-backups" / stamp / dest.name
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dest), str(backup))
        backups[str(dest)] = str(backup)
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
        instructions = profile / (
            ".claude/CLAUDE.md" if client == "claude-code" else ".codex/AGENTS.md"
        )
        # Existing canonical Claude router symlink is already authoritative; never modify its target.
        if not (
            instructions.is_symlink()
            and instructions.resolve() == ROOT / "home/CLAUDE.md"
        ):
            block(instructions, rules_router(), args.unlink)
        config = profile / (
            ".claude/settings.json" if client == "claude-code" else ".codex/hooks.json"
        )
        command = shlex.quote(str(binary)) + " hook --client " + client
        mutate_hooks(config, command, client_contract(client)["events"], args.unlink)
        native_registrations(
            client, profile, binary, selected_mcp, args.unlink, journal
        )
        extraction_permissions(client, profile, journal, args.unlink)
    if not args.unlink or journal_path.exists():
        write(journal_path, json.dumps(journal, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
