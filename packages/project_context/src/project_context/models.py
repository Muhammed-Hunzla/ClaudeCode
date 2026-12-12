"""Shared validation and serialization helpers."""

import importlib
import importlib.util
import json
import sys
from datetime import UTC, datetime
from types import ModuleType
from typing import Any

# Source-ID prefix of user prompts recorded by the native prompt hook (as opposed to
# the same message later read from the client's transcript file).
PROMPT_SOURCE_PREFIX = "prompt:"
# User-run maintenance commands of the CLI. Space-scoped like every other command, but they
# accept ANY_SPACE_FLAG, which only the user may pass (the command guard denies it to agents).
# Shared by cli.py and command_guard.py; kept here so the guard never imports the CLI.
ADMIN_COMMANDS = frozenset(
    {"forget", "condense", "doctor", "import-history", "import-transcript", "import-export"}
)
ANY_SPACE_FLAG = "--any-space"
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


def is_injected_context(text: str) -> bool:
    """Whether a captured message is hook-injected context (leading space ignored)."""
    return text.lstrip().startswith(INJECTED_CONTEXT_PREFIXES)


def load_module(name: str) -> ModuleType:
    """Import a sibling module at call time; a test stub in sys.modules takes precedence.

    Used for modules written by other build steps, so an import never fails at load time.
    """
    return importlib.import_module(f"project_context.{name}")


def module_exists(module: str) -> bool:
    """Whether a sibling module is present: a test stub in sys.modules, else a findable file.

    Only a module that cannot be found counts as absent; one that is there but fails to import
    is a failure the caller reports.
    """
    name = f"project_context.{module}"
    if name in sys.modules:
        return sys.modules[name] is not None
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001 - a broken parent or spec: let the import report it
        return True


def call_optional(
    messages: list[str], label: str, module: str, function: str, *args: Any, **kwargs: Any
) -> Any:
    """Call a function another build step provides; None when skipped or failed.

    Skipped silently when the module or the function does not exist yet; any other failure
    (import time, an import inside the module, or the call) appends `<label> unavailable
    (<ExceptionName>)` to `messages`. Only the exception's name is shown: a message can hold a
    path or a secret. Shared by the session card and the SessionStart hook.
    """
    if not module_exists(module):
        return None
    try:
        target = getattr(load_module(module), function, None)
        if target is None:  # an older build of the module without this function
            return None
        return target(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - callers run on hook paths that must not fail
        messages.append(f"{label} unavailable ({type(exc).__name__})")
        return None


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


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
