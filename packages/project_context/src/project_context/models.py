"""Shared validation and serialization helpers."""

import importlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Source-ID prefix of user prompts recorded by the native prompt hook (as opposed to
# the same message later read from the client's transcript file).
PROMPT_SOURCE_PREFIX = "prompt:"
# User-run maintenance commands of the CLI. Space-scoped like every other command, but they
# accept ANY_SPACE_FLAG, which only the user may pass (the command guard denies it to agents).
# Shared by cli.py and command_guard.py; kept here so the guard never imports the CLI.
ADMIN_COMMANDS = frozenset(
    {
        "forget",
        "condense",
        "slim",
        "retire",
        "doctor",
        "import-history",
        "import-transcript",
        "import-export",
    }
)
ANY_SPACE_FLAG = "--any-space"


def apply_command(*words: str, any_space: bool = False) -> str:
    """The command a preview tells the user to run (forget, slim, retire): the same words
    with --yes, keeping --any-space when the preview needed it to reach another space."""
    flag = [ANY_SPACE_FLAG] if any_space else []
    return " ".join(["project-context", *words, *flag, "--yes"])

# Stop-hook block reasons start with these. Codex replays a Stop reason as the next prompt, so
# the prompt hook must not begin a new turn for one (that would reset the turn's checks).
EXTRACTION_CONTINUATION = "PROJECT_CONTEXT_EXTRACTION_CONTINUE: "
RECORD_CONTINUATION = "PROJECT_CONTEXT_RECORD_CHECK: "
VERIFY_CONTINUATION = "PROJECT_CONTEXT_VERIFY: "
STOP_CONTINUATIONS = (EXTRACTION_CONTINUATION, RECORD_CONTINUATION, VERIFY_CONTINUATION)
# SessionStart `source` values the session card shapes itself for; the hook treats any other
# (or a missing one) as startup.
START_SOURCES = frozenset({"startup", "resume", "clear", "compact", "fork"})


def is_continuation(text: str) -> bool:
    """Whether a prompt or captured message is a replayed Stop reason (leading space ignored).

    The one rule for the prompt hook (begin no new turn) and extraction (never user evidence).
    """
    return text.lstrip().startswith(STOP_CONTINUATIONS)


# Starts of every text the hooks inject; the emitters build their text from these, so a captured
# copy is recognised and never treated as user evidence (extraction) or memory (retrieval).
LOOKUP_START = "PROJECT CONTEXT LOOKUP"  # retrieval.POINTER_HEADER and older excerpt packets
REQUIREMENT_START = "ACTIVE SESSION REQUIREMENT: "  # hooks.ACTIVE_REQUIREMENT
GATE_START = "IMPLEMENTATION GATE: "  # hooks.MODULAR_CHECKPOINT
UNAVAILABLE_START = "PROJECT CONTEXT UNAVAILABLE: "  # hooks.CONTEXT_UNAVAILABLE
CARD_START = "SESSION CARD ("  # continuity.session_card
INJECTED_CONTEXT_PREFIXES = (
    LOOKUP_START,
    REQUIREMENT_START,
    GATE_START,
    UNAVAILABLE_START,
    CARD_START,
)


# Starts of host-injected context: Codex sends instruction files (AGENTS.md) and environment
# blocks as role=user messages, recognisable only by their opening heading or tag. File-attachment
# wrappers and question-card replies are user-authored and deliberately absent from this list.
HOST_INJECTED_PREFIXES = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<hook_prompt",
    "<external_codex_apps_open_page>",
)
# Every captured text that is injected context, never evidence: hook text and host text.
NOT_EVIDENCE_PREFIXES = (*INJECTED_CONTEXT_PREFIXES, *HOST_INJECTED_PREFIXES)


def is_injected_context(text: str) -> bool:
    """Whether a captured message is hook- or host-injected context (leading space ignored).

    The one rule for extraction (never user evidence), retrieval (never memory) and the
    events search index (never indexed)."""
    return text.lstrip().startswith(NOT_EVIDENCE_PREFIXES)


def call_optional(
    messages: list[str], label: str, module: str, function: str, *args: Any, **kwargs: Any
) -> Any:
    """Call `module.function` of this package so a failure only adds a notice; None on failure.

    A failure (importing the module, an import inside it, or the call) appends `<label>
    unavailable (<ExceptionName>)` to `messages`. Only the exception's name is shown: a message
    can hold a path or a secret. Shared by the session card and the SessionStart hook, whose
    optional lines must never break the hook.
    """
    try:
        target = getattr(importlib.import_module(f"{__package__}.{module}"), function)
        return target(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - callers run on hook paths that must not fail
        messages.append(f"{label} unavailable ({type(exc).__name__})")
        return None


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def read_json(path: Path, default: Any = None, encoding: str | None = None) -> Any:
    """The parsed JSON file, or `default` when it is missing, unreadable or not valid JSON."""
    try:
        return json.loads(path.read_text(encoding=encoding))
    except (OSError, ValueError, RecursionError):
        return default


def read_json_object(path: Path, encoding: str | None = None) -> dict[str, Any]:
    """The JSON object in a file; `{}` when it is missing, unreadable, invalid or not an object."""
    data = read_json(path, None, encoding)
    return data if isinstance(data, dict) else {}


def require_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")
    return value


# Ranking of current facts (spec §5.3): confirmed > observed > proposed. Lower is better.
LEVEL_RANK = {"confirmed": 0, "observed": 1, "proposed": 2}


def better_level(current: str, incoming: str) -> str:
    """A merge never downgrades a level; statuses outside LEVEL_RANK (disputed) are kept."""
    if (
        current in LEVEL_RANK
        and incoming in LEVEL_RANK
        and LEVEL_RANK[incoming] < LEVEL_RANK[current]
    ):
        return incoming
    return current
