"""PreToolUse guards that run in every folder, before project resolution. They fail closed."""

import shlex
from typing import Any

SHELL_TOOLS = frozenset({"bash", "exec_command", "shell", "shell_command"})
# Tools that write files directly (Claude Code, Codex and MCP filesystem names).
WRITE_TOOLS = frozenset(
    {"write", "edit", "multiedit", "notebookedit", "apply_patch", "write_file", "edit_file"}
)


def tool_name(payload: dict[str, Any]) -> str:
    return str(payload.get("tool_name", "")).lower().split("__")[-1].rsplit(".", 1)[-1]


def namespaced(payload: dict[str, Any]) -> bool:
    """A raw tool name with a namespace (`mcp__srv__read`, `fs.read`): its last part may look
    like a known tool, but what it does with its arguments is not known."""
    raw = str(payload.get("tool_name", ""))
    return "__" in raw or "." in raw


def tool_input(payload: dict[str, Any]) -> dict[str, Any]:
    args = payload.get("tool_input") or payload.get("arguments") or {}
    return args if isinstance(args, dict) else {}


def malformed_input(payload: dict[str, Any]) -> bool:
    """A non-empty tool input that is not an object: its paths and text cannot be checked."""
    return any(
        payload.get(key) and not isinstance(payload.get(key), dict)
        for key in ("tool_input", "arguments")
    )


def session_id(payload: dict[str, Any]) -> str:
    """The hook payload's session (Claude `session_id`, Codex `session_id` or `thread_id`)."""
    return str(payload.get("session_id") or payload.get("thread_id") or "")


def command_text(args: dict[str, Any]) -> str:
    command = args.get("command") or args.get("cmd") or ""
    if isinstance(command, list):
        return shlex.join(str(part) for part in command)
    return str(command)


# Longer shell commands are denied before any guard parses them: command_guard is superlinear
# on one long word (2 MB took ~43 s), which could outlast the client's hook timeout.
MAX_SHELL_COMMAND = 256 * 1024
TOO_LONG = (
    "Blocked: the call could not be checked ({why}), so it is denied. Put the long text in a "
    "file and pass its path, or ask the user to run it."
)
MALFORMED = (
    "Blocked: the call could not be checked (its tool input is not an object), so it is "
    "denied. Retry with named arguments, or ask the user to run it."
)


def oversized_command(payload: dict[str, Any], limit: int) -> str | None:
    """Why a shell call's command is too long to check (over limit characters), else None."""
    if tool_name(payload) not in SHELL_TOOLS:
        return None
    if len(command_text(tool_input(payload))) <= limit:
        return None
    return f"the command is too long (over {limit} characters)"


def deny(reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def check(
    payload: dict[str, Any], engine: Any = None, client: str | None = None
) -> dict[str, Any] | None:
    """Secret, command and space-wall guards; any internal error denies the call."""
    try:
        from . import command_guard, secret_guard, wall_guard

        if malformed_input(payload):  # a string input would read as {} below (fail closed)
            return deny(MALFORMED)
        too_long = oversized_command(payload, MAX_SHELL_COMMAND)
        if too_long:  # before any parsing (Task 15 fix round 2)
            return deny(TOO_LONG.format(why=too_long))
        reason = (
            secret_guard.check_tool_call(payload)
            or command_guard.check(payload)
            or wall_guard.guard(payload, engine, client)
        )
    except Exception as exc:  # noqa: BLE001 - fail closed on any guard error
        return deny(
            "Tool guard unavailable ("
            + type(exc).__name__
            + "); the call was blocked. Retry, or ask the user to run it."
        )
    return deny(reason) if reason else None
