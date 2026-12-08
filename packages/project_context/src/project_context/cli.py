"""Portable CLI. stdout is JSON or MCP; diagnostics never include input payloads."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from .engine import Engine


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
        "doctor",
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
    hook = sub.add_parser("hook")
    hook.add_argument("--client", required=True, choices=["claude-code", "codex"])
    sub.add_parser("mcp")
    sub.add_parser("projects")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    # Unparseable hook input cannot name its event; prompt-time is the safe default.
    hook_event = "UserPromptSubmit"
    try:
        engine = Engine(args.registry)
        result: Any
        command = args.command
        if command == "mcp":
            from .mcp_server import serve

            serve(engine)
            return 0
        if command == "hook":
            from . import hooks

            payload = json.load(sys.stdin)
            if isinstance(payload, dict):
                hook_event = str(payload.get("hook_event_name") or hook_event)
            result = hooks.handle_hook(engine, args.client, payload)
        elif command == "register":
            from .routing import publish_context

            result = engine.register(args.root, args.name)
            publish_context(engine, result["project_id"])
        elif command == "resolve":
            result = engine.resolve_project(args.client, args.session, args.project, args.workspace)
        elif command == "bind":
            result = engine.bind_session(args.client, args.session, args.project)
        elif command == "projects":
            result = engine.projects()
        elif command in ("status", "doctor"):
            result = engine.get_project_status(args.project)
            if command == "doctor":
                with engine.connect(args.project) as db:
                    result["integrity_check"] = db.execute("PRAGMA integrity_check").fetchone()[0]
                result["context_router"] = (
                    engine.project_root(args.project) / ".project-memory/context/index.md"
                ).is_file()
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
        return 0
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        if args.command == "hook":
            # Failing open is visible; do not silently claim context was checked. When the
            # store fails, PreToolUse deliberately allows the tool (ADR 0006: checkpoint,
            # not a security boundary) rather than blocking every edit on a locked database.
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
            print(json.dumps(output))
            return 0
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
