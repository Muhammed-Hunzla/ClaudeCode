"""Portable CLI. stdout is JSON or MCP; diagnostics never include input payloads."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import models
from .engine import Engine

# Subcommands that run without opening the project registry.
LOCAL_CHECKS = frozenset({"rules-budget", "changelog-check"})
# Every command an agent runs (directly, or as the hooks' and rules' CLI fallback) sees only
# the active space (spec §4.6): a project id of another space is "Unknown project ID". The CLI
# has no session, so the space comes from CLAUDE_PROJECT_DIR or the cwd.
SPACE_SCOPED_COMMANDS = frozenset(
    {
        "register",  # admit_root refuses a root outside the active space
        "projects",
        "resolve",
        "bind",
        "search",
        "fetch",
        "prepare",
        "record",
        "knowledge",
        "decision",
        "entity",
        "claim-extraction",
        "complete-extraction",
        "extraction-status",
        "reuse-preflight",
        "design-preflight",
        "visual-proof",
        "verify-command",
        "status",
        "backup",
        "publish",
        "graph",
    }
)
# Base-checked as well (cli._check_cli_base), though not space-scoped: the MCP server picks its
# space from its folder at start, and restore opens a snapshot store. Every other command is
# either scoped or opens no project store: hook (the session pin decides), selftest (its own
# HOME), space (markers only), rules-budget and changelog-check (local files).
BASE_CHECKED_COMMANDS = frozenset({"mcp", "restore"})
# User-run maintenance (forget, condense, slim, retire, doctor, the explicit imports) is
# space-scoped too, but accepts --any-space so the user can repair or clean any space's store
# from anywhere.
# The command guard denies --any-space to agents. register and restore take paths, not ids.
ADMIN_COMMANDS = models.ADMIN_COMMANDS


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="project-context")
    p.add_argument("--registry", type=Path)
    sub = p.add_subparsers(dest="command", required=True)
    register = sub.add_parser("register")
    register.add_argument("root", type=Path)
    register.add_argument("--name")
    resolve = sub.add_parser("resolve")
    resolve.add_argument("--client", required=True)
    resolve.add_argument("--session", required=True)
    resolve.add_argument("--project")
    resolve.add_argument("--workspace", action="append", default=[])
    bind = sub.add_parser("bind")
    bind.add_argument("project")
    bind.add_argument("--client", required=True)
    bind.add_argument("--session", required=True)
    for name in (
        "status",
        "publish",
        "graph",
        "backup",
        "import-history",
        "extraction-status",
    ):
        q = sub.add_parser(name)
        q.add_argument("project")
    for name in (
        "search",
        "fetch",
        "record",
        "decision",
        "prepare",
        "knowledge",
        "entity",
        "claim-extraction",
        "complete-extraction",
        "reuse-preflight",
        "design-preflight",
        "visual-proof",
    ):
        q = sub.add_parser(name)
        q.add_argument("project")
        q.add_argument("value", help="Query, comma-separated evidence IDs, or JSON payload")
        q.add_argument("--budget", type=int, default=2000)
        q.add_argument("--filters", default="{}")
    for name in ("import-transcript", "import-export"):
        q = sub.add_parser(name)
        q.add_argument("project")
        q.add_argument("path", type=Path)
        q.add_argument(
            "--source", required=True, help="Client name or explicitly selected export scope"
        )
    restore = sub.add_parser("restore")
    restore.add_argument("snapshot", type=Path)
    restore.add_argument("destination", type=Path)
    doctor = sub.add_parser("doctor")
    doctor.add_argument("project", nargs="?")
    doctor.add_argument("--check", action="append", dest="checks", metavar="NAME")
    doctor.add_argument("--no-network", action="store_true")
    doctor.add_argument(
        "--repair",
        action="store_true",
        help="rebuild the named project's records search index when it is out of step",
    )
    sub.add_parser("selftest")
    verify = sub.add_parser("verify-command")
    verify.add_argument("project")
    verify.add_argument("command_text", nargs="?")
    verify.add_argument("--timeout", type=int)
    verify.add_argument("--clear", action="store_true")
    condense = sub.add_parser("condense")
    condense.add_argument("project")
    condense.add_argument("--topic")
    forget = sub.add_parser("forget")
    forget.add_argument("project")
    forget.add_argument("target", help="Record id, person entity id, or person name")
    forget.add_argument("--yes", action="store_true", help="Delete; without it, only preview")
    slim = sub.add_parser("slim")
    slim.add_argument("project")
    slim.add_argument(
        "--yes", action="store_true", help="Back up, then shrink; without it, only preview"
    )
    retire = sub.add_parser("retire")
    retire.add_argument("project")
    retire.add_argument(
        "--yes",
        action="store_true",
        help="Back up, unregister, move the store to _to_delete/; without it, only preview",
    )
    hook = sub.add_parser("hook")
    hook.add_argument("--client", required=True, choices=["claude-code", "codex"])
    space = sub.add_parser("space")
    space_commands = space.add_subparsers(dest="space_command", required=True)
    new_space = space_commands.add_parser("new")
    new_space.add_argument("space_id")
    new_space.add_argument("--name")
    space_commands.add_parser("list")
    space_commands.add_parser(
        "refresh", help="Regenerate every company's walls (personal locations included)"
    )
    budget = sub.add_parser("rules-budget")
    budget.add_argument("--paths", nargs="+", type=Path)
    budget.add_argument("--text", action="store_true")
    changelog = sub.add_parser("changelog-check")
    changelog.add_argument("path", type=Path, nargs="?", default=Path("CHANGELOG.md"))
    changelog.add_argument("--text", action="store_true")
    sub.add_parser("mcp")
    sub.add_parser("projects")
    # Accepted before the subcommand or after it, by admin commands only (checked in main).
    any_space_help = "user only: act on a project of another space (the guard denies agents)"
    p.add_argument(
        models.ANY_SPACE_FLAG, action="store_true", dest="any_space_global", help=any_space_help
    )
    for name in ADMIN_COMMANDS:
        sub.choices[name].add_argument(
            models.ANY_SPACE_FLAG, action="store_true", dest="any_space", help=any_space_help
        )
    return p


def _local_check(args: argparse.Namespace) -> int:
    """Checks that need no project store; exit 1 when the check fails."""
    lines: list[str]
    if args.command == "rules-budget":
        from . import rules_budget

        result = rules_budget.report(args.paths or rules_budget.default_paths())
        failed = result["status"] == "fail"
        text = rules_budget.message(result)
        lines = [text] if text else []
    else:
        from . import changelog_format

        result = changelog_format.report(args.path)
        failed = bool(result["problems"])
        lines = ["[DOCS] CHANGELOG " + problem for problem in result["problems"]]
    if not args.text:
        print(json.dumps(result))
    elif lines:
        print("\n".join(lines))
    return 1 if failed else 0


def _forget_report(
    project: str, target: str, result: dict[str, Any], any_space: bool = False
) -> tuple[str, int]:
    """Readable forget preview or result, and the exit code (2: text may still be on disk)."""
    preview = result["dry_run"]
    lines = [
        ("Preview (nothing changed): forget would delete " if preview else "Forgot: deleted ")
        + f"{result['records']} records, {result['entities']} entities, "
        f"{result['relations']} relations and {result['events']} source events; "
        f"{result['updated_records']} kept records lose forgotten evidence."
    ]
    if result.get("physical_removal_only"):
        lines = [
            "Already forgotten: " + ("--yes reruns" if preview else "reran") + " only the "
            "physical removal (VACUUM, WAL truncation, projection)."
        ]
    details = result.get("details", {})
    for key, label in (
        ("people", "People matched"),
        ("records", "Records"),
        ("entities", "Entities"),
    ):
        group = details.get(key, {"shown": [], "more": 0})
        total = len(group["shown"]) + group["more"]
        if not total:
            continue
        lines.append(f"{label} ({total}):")
        for item in group["shown"]:
            if key == "records":
                lines.append(
                    f"  - [{_shown(item['kind'])}] {_shown(item['title'])}  ({_shown(item['id'])})"
                )
            else:
                kind = f" [{_shown(item['kind'])}]" if "kind" in item else ""
                lines.append(f"  - {_shown(item['name'])}{kind}  ({_shown(item['id'])})")
        if group["more"]:
            lines.append(f"  ... and {group['more']} more")
    if preview:
        lines.append(
            "To delete permanently, run: "
            + models.apply_command("forget", _shown(project), _shown(target), any_space=any_space)
        )
        return "\n".join(lines), 0
    for path in result.get("backups_untouched", []):
        lines.append(f"Backup not modified (still holds the forgotten text): {_shown(path)}")
    if result.get("physical_removal_complete"):
        return "\n".join(lines), 0
    lines.append(
        "WARNING: the forgotten text may still be on disk: physical removal did not finish "
        f"(vacuumed={result.get('vacuumed')}, wal_truncated={result.get('wal_truncated')}, "
        f"projection={_shown(result.get('projection'))}). Close other project-context "
        f"sessions, then run: {_shown(result.get('retry'))}"
    )
    return "\n".join(lines), 2


def _records_index(engine: Engine, project: str, repair: bool, any_space: bool) -> dict[str, Any]:
    """The named project's records_fts state; with `repair`, rebuild it when out of step.

    Only this project's store is opened (the engine's space scoping already applied), through
    the normal writable connection; health's records_index check stays read-only."""
    from contextlib import closing

    from . import storage
    from .ingest import redact_secrets

    with closing(engine.connect(project)) as db, db:
        in_step = storage.records_fts_in_step(db)
        if in_step or not repair:
            state: dict[str, Any] = {"in_step": in_step, "repaired": False}
            if not in_step:
                flag = f" {models.ANY_SPACE_FLAG}" if any_space else ""
                state["fix"] = redact_secrets(f"project-context doctor {project} --repair{flag}")
            return state
        storage.rebuild_records_fts(db)
        state = {"in_step": storage.records_fts_in_step(db), "repaired": True}
        if not state["in_step"]:
            state["note"] = (
                "the index is still out of step after the rebuild; check integrity_check, "
                "then run the doctor again"
            )
        return state


def _check_cli_base(args: argparse.Namespace) -> None:
    """Second wall layer for the CLI (the first is the PreToolUse text guard): while walls
    exist, a space-scoped command refuses a folder that any session can reach outside its
    own space (spaces.cli_base_refusal), so a guard miss cannot reach another space's memory.
    The folder is the one retrieval.current_space reads: CLAUDE_PROJECT_DIR, else the cwd.
    No command is exempt: the LaunchAgent runs `doctor --any-space` (not checked here)."""
    import os

    from . import spaces, wall_guard

    base = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    with spaces.one_view():
        if not wall_guard.walls_exist():
            return
        reason = spaces.cli_base_refusal(base)
    if reason:
        raise ValueError(reason)


def _refresh_indexes(engine: Any, project: str | None) -> dict[str, list[str]]:
    """retrieval.refresh_indexes without the prompt path's graph cap, for `project` or every
    project of the active space; only projects with warnings are listed (type names only)."""
    from . import retrieval

    ids = [project] if project else [row["project_id"] for row in engine.projects()]
    found: dict[str, list[str]] = {}
    for project_id in ids:
        try:
            warnings = retrieval.refresh_indexes(engine, project_id, None)
        except Exception as exc:  # noqa: BLE001 - one project never stops the doctor
            warnings = [f"index refresh unavailable: {type(exc).__name__}"]
        if warnings:
            found[project_id] = list(warnings)
    return found


def _shown(value: Any) -> str:
    """Stored text as one safe line: any newline or control character makes it a repr()."""
    text = str(value)
    return text if text.isprintable() else repr(text)


def main(argv: list[str] | None = None) -> int:
    command_line = parser()
    args = command_line.parse_args(argv)
    any_space = args.any_space_global or getattr(args, "any_space", False)
    if args.any_space_global and args.command not in ADMIN_COMMANDS:
        command_line.error(
            f"{models.ANY_SPACE_FLAG} is accepted only by: " + ", ".join(sorted(ADMIN_COMMANDS))
        )
    # Unparseable hook input cannot name its event; prompt-time is the safe default.
    hook_event = "UserPromptSubmit"
    payload: Any = None
    try:
        if args.command == "hook":
            # Read before the engine starts so the guards still see the call if it cannot.
            payload = json.load(sys.stdin)
            if isinstance(payload, dict):
                hook_event = str(payload.get("hook_event_name") or hook_event)
        if args.command in LOCAL_CHECKS:
            return _local_check(args)
        if args.command == "selftest":
            # Runs in its own throwaway HOME: the real project store is never opened.
            from . import selftest

            outcome = selftest.run()
            print(json.dumps(outcome, ensure_ascii=False, default=str))
            return 0 if outcome.get("ok") else 1
        engine = Engine(args.registry)
        scoped = args.command in SPACE_SCOPED_COMMANDS or (
            args.command in ADMIN_COMMANDS and not any_space
        )
        if scoped or args.command in BASE_CHECKED_COMMANDS:
            _check_cli_base(args)  # before any store is opened or the MCP server starts
        if scoped:
            from .retrieval import current_space

            engine.space = current_space()
        result: Any
        exit_code = 0
        command = args.command
        if command == "mcp":
            from .mcp_server import serve

            serve(engine)
            return 0
        if command == "hook":
            from . import hooks

            result = hooks.handle_hook(engine, args.client, payload)
        elif command == "space":
            from . import spaces as space_tools

            if args.space_command == "new":
                result = space_tools.create_space(args.space_id, args.name)
            elif args.space_command == "refresh":
                result = space_tools.with_wall_refresh({}, None)
                result.setdefault("walls", "no company space: nothing to write")
            else:
                result = space_tools.describe_spaces()
        elif command == "register":
            from .routing import publish_context
            from .spaces import with_wall_refresh

            result = engine.register(args.root, args.name)
            publish_context(engine, result["project_id"])
            with_wall_refresh(result, Path(result["root"]))
        elif command == "resolve":
            result = engine.caller_resolve(
                args.client, args.session, args.project, args.workspace, may_bind=False
            )
        elif command == "bind":
            result = engine.bind_session(args.client, args.session, args.project)
        elif command == "projects":
            result = engine.projects()
        elif command == "status":
            result = engine.get_project_status(args.project)
        elif command == "doctor":
            from dataclasses import asdict

            from . import health, storage
            from .identity import default_registry_dir

            if args.repair and not args.project:
                raise ValueError(
                    "--repair needs a project: project-context doctor PROJECT --repair"
                )
            selected = health.select(args.checks)  # Unknown names fail before any write.
            # Only the default registry's run may update health.json, which the session card
            # reads; another registry's stores never stand in for the real ones.
            shared_registry = engine.registry_dir == default_registry_dir()
            result = {}
            if args.project:
                root = engine.project_root(args.project)
                try:
                    result = engine.get_project_status(args.project)
                    with engine.connect(args.project) as db:
                        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
                    result["integrity_check"] = integrity
                except storage.MigrationError as exc:
                    # Surface the failed upgrade (cause, backup path, retry time) instead of
                    # failing.
                    result = {
                        "project_id": args.project,
                        "root": str(root),
                        "store_error": str(exc),
                    }
                result["migration_failure"] = storage.migration_failure(root)
                result["context_router"] = (root / ".project-memory/context/index.md").is_file()
                if "store_error" not in result:
                    # Before the checks run, so records_index reports the repaired store.
                    result["records_index"] = _records_index(
                        engine, args.project, args.repair, any_space
                    )
                elif args.repair:
                    result["records_index"] = {
                        "repaired": False,
                        "reason": "the store could not be opened (see store_error); "
                        "nothing was rebuilt",
                    }
            if not args.checks and "store_error" not in result:
                # Plain doctor (the LaunchAgent's daily run): the uncapped index refresh, so a
                # code graph the prompt path defers (over PROMPT_GRAPH_BYTES) is indexed here.
                result["index_refresh"] = _refresh_indexes(engine, args.project)
            # No time limit: the user (or the LaunchAgent) asked for every selected check.
            checks = health.run(
                selected,
                network=not args.no_network,
                deadline=None,
                registry=engine.registry_dir,
            )
            result["health"] = {
                "ok": all(check.ok or check.skipped for check in checks),
                "status_path": str(health.write_status(checks)) if shared_registry else None,
                "checks": [asdict(check) for check in checks],
            }
            exit_code = 0 if result["health"]["ok"] else 1
        elif command == "search":
            result = engine.search_context(
                args.project, args.value, json.loads(args.filters), budget_tokens=args.budget
            )
        elif command == "fetch":
            result = engine.fetch_evidence(args.project, args.value.split(","), args.budget)
        elif command == "record":
            result = engine.record_event(args.project, json.loads(args.value))
        elif command == "prepare":
            result = engine.prepare_prompt(args.project, **json.loads(args.value))
        elif command == "extraction-status":
            result = engine.extraction_status(args.project)
        elif command == "claim-extraction":
            result = engine.claim_extraction(args.project, **json.loads(args.value))
        elif command == "complete-extraction":
            result = engine.complete_extraction(args.project, **json.loads(args.value))
        elif command == "reuse-preflight":
            from .reuse_gate import record_preflight

            result = record_preflight(engine, args.project, **json.loads(args.value))
        elif command == "design-preflight":
            from .design_gate import record_design

            result = record_design(engine, args.project, **json.loads(args.value))
        elif command == "visual-proof":
            from .design_gate import record_visual_proof

            result = record_visual_proof(engine, args.project, **json.loads(args.value))
        elif command == "verify-command":
            from .verify_gate import command_config, public_config

            result = public_config(
                command_config(engine, args.project, args.command_text, args.timeout, args.clear)
            )
        elif command == "condense":
            from .knowledge import condense

            result = condense(engine, args.project, args.topic)
        elif command == "forget":
            from .knowledge import forget

            result = forget(engine, args.project, args.target, dry_run=not args.yes)
        elif command == "slim":
            from .slim import slim

            result = slim(engine, args.project, dry_run=not args.yes)
        elif command == "retire":
            from .retire import retire

            result = retire(engine, args.project, dry_run=not args.yes)
            if args.yes:
                from .spaces import with_wall_refresh

                with_wall_refresh(result, Path(result["root"]))
        elif command == "knowledge":
            result = engine.record_record(args.project, **json.loads(args.value))
        elif command == "entity":
            result = engine.record_entity(args.project, **json.loads(args.value))
        elif command == "decision":
            result = engine.record_decision(args.project, **json.loads(args.value))
        elif command == "publish":
            from .routing import publish_context

            result = publish_context(engine, args.project)
        elif command == "graph":
            from .context_graph import refresh_context_graph

            result = refresh_context_graph(engine, args.project)
        elif command == "backup":
            from .operations import backup

            result = backup(engine, args.project)
        elif command == "restore":
            from .operations import restore

            result = restore(args.snapshot, args.destination)
        elif command == "import-history":
            from .imports import import_history

            result = import_history(engine, args.project)
        elif command == "import-transcript":
            from .imports import import_transcript

            result = import_transcript(engine, args.project, args.path, args.source)
        else:
            from .imports import import_export

            result = import_export(engine, args.project, args.path, args.source)
        print(json.dumps(result, ensure_ascii=False, default=str))
        if command == "forget":
            # stdout stays JSON; the person running forget reads this on stderr.
            text, code = _forget_report(args.project, args.target, result, any_space)
            print(text, file=sys.stderr)
            return code
        if command == "slim":
            from .slim import report

            print(report(args.project, result, any_space), file=sys.stderr)
        if command == "retire":
            from .retire import report as retire_report

            print(retire_report(args.project, result, any_space), file=sys.stderr)
        if command == "register" and result.get("warning"):
            print("Warning: " + result["warning"], file=sys.stderr)
        return exit_code
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        if args.command == "hook":
            # Failing open is visible; do not silently claim context was checked. When the
            # store fails, the PreToolUse reuse checkpoint allows the tool (ADR 0006: checkpoint,
            # not a security boundary), but the secret and command guards still run and deny.
            message = (
                "Project context unavailable ("
                + type(exc).__name__
                + "). Retry project-context doctor/search before relying on historical "
                "context; disclose unresolved gaps."
            )
            if hook_event in {"SessionStart", "UserPromptSubmit"}:
                output: dict[str, Any] = {
                    "hookSpecificOutput": {
                        "hookEventName": hook_event,
                        "additionalContext": message,
                    }
                }
            else:
                output = {"systemMessage": message}
                if hook_event == "PreToolUse" and isinstance(payload, dict):
                    from .tool_guard import check as guard_tool_call

                    output = guard_tool_call(payload, client=args.client) or output
            print(json.dumps(output))
            return 0
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
