"""Native host events -> the single context engine. No model/API calls."""

import contextlib
import hashlib
import json
import re
import sqlite3
import subprocess
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import git_tools, storage
from .extraction_lifecycle import CONTINUATION, begin_turn, instruction, stop_gate
from .identity import container_reason
from .imports import _cwd_matches, import_history, import_transcript, transcript_matches_project
from .ingest import keyed, tool_capture_body
from .models import (
    GATE_START,
    REQUIREMENT_START,
    START_SOURCES,
    UNAVAILABLE_START,
    call_optional,
    is_continuation,
)
from .shell_words import SCRATCH_ROOTS

HOOK_BUDGET_BYTES = 2000
MODULAR_CHECKPOINT = (
    GATE_START + "For code changes, follow canonical reusability.md. "
    "Before editing, inspect existing code and state the reuse map. "
    "After the last edit, read final shared code and all consumers, verify variants, "
    "and report Reuse review. Share the common pipeline, not just helpers.\n"
)
ACTIVE_REQUIREMENT = REQUIREMENT_START
CONTEXT_UNAVAILABLE = (
    UNAVAILABLE_START + "normal lookup and read-only "
    "fallback failed. Capture and audit are unpersisted. Do not infer no history; "
    "resolve the context-store failure before context-dependent work."
)
# Shown when a degraded lookup carries no warning of its own: degradation is never silent.
LOOKUP_UNAVAILABLE = "context lookup unavailable"
POST_COMPACT_NO_SESSION = "context show-once reset skipped: no session id"
# Events that answer with wall_guard.SEALED_NOTICE when the session's space is sealed.
SEALED_EVENTS = frozenset({"SessionStart", "UserPromptSubmit", "Stop"})


def _response(event: str, text: str) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def _render_context(
    directive: str, project_id: str, packet: dict[str, Any], notices: list[str]
) -> str:
    """Policy lines, then (only when there is something to say) the pointer block."""
    from .retrieval import render_pointers

    items = list(packet.get("pointers") or [])
    status = str(packet.get("status") or "ok")
    head = (ACTIVE_REQUIREMENT + directive + "\n" if directive else "") + MODULAR_CHECKPOINT
    tail = ("notices: " + "; ".join(notices) + "\n") if notices else ""
    while True:
        show = bool(items or notices or status == "degraded")
        block = render_pointers(project_id, status, items) if show else ""
        text = head + block + tail
        if len(text.encode()) <= HOOK_BUDGET_BYTES or not items:
            break
        items.pop()
    if len(text.encode()) > HOOK_BUDGET_BYTES:
        text = text.encode()[:HOOK_BUDGET_BYTES].decode("utf-8", errors="ignore")
    return text


def _delivered(packet: dict[str, Any], text: str) -> list[Any]:
    """The packet's pointers whose rendered line is in the emitted text (budget cuts drop some)."""
    return [
        pointer
        for pointer in packet.get("pointers") or []
        if "\n- " + pointer.render() + "\n" in text
    ]


def _read_only_pointers(
    engine: Any,
    project_id: str,
    prompt: str,
    client: str = "",
    session: str = "",
    notes: list[str] | None = None,
) -> dict[str, Any] | None:
    """Store write failed: event pointers from the read-only path; None if that fails too.

    The pin wall is checked as `retrieval.pointers` checks it (engine.project_root applies the
    active space): a wall that refuses, or cannot be checked, gives a degraded packet with no
    pointers, never another space's evidence, and says why in `notes`.
    """
    from . import retrieval

    degraded: dict[str, Any] = {"status": "degraded", "pointers": [], "retrieval_id": None}
    try:
        root = engine.project_root(project_id)
    except (OSError, ValueError, sqlite3.Error):
        return None
    if retrieval.context_paused(root) or retrieval.should_skip(prompt):
        return degraded
    if not retrieval.space_allows(engine, project_id, client, session, notes):
        return degraded
    try:
        packet = retrieval.read_only_search(engine, project_id, prompt, budget_tokens=1100)
    except (OSError, ValueError, sqlite3.Error):
        return None
    terms = retrieval.query_terms(retrieval.pointer_query(prompt))
    degraded["pointers"] = [
        retrieval.event_pointer(row)
        for row in packet["evidence"]
        if retrieval.coverage(terms, row["body"]) >= retrieval.MIN_ITEM_SCORE
    ][: retrieval.POINTER_LIMIT]
    return degraded


def _unsafe_workspace(path: Path) -> bool:
    generated = any(
        part == "Codex"
        and index + 2 < len(path.parts)
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.parts[index + 1])
        for index, part in enumerate(path.parts)
    )
    return (
        (generated and not (path / ".git").exists())
        or path in (Path("/"), Path.home().resolve())
        or any(path.is_relative_to(root) for root in SCRATCH_ROOTS)
    )


def _in_active_space(engine: Any, root: Path) -> bool:
    """A folder of another space (or any folder, for a sealed session) is never auto-enrolled."""
    from .retrieval import in_space

    return in_space(getattr(engine, "space", None), root)


def _resolve(engine: Any, client: str, session: str, payload: dict[str, Any]):
    cwd = payload.get("cwd") or payload.get("working_directory")
    explicit = payload.get("project_ref")
    if not explicit and payload.get("prompt"):
        prompt = str(payload["prompt"])
        mentions = set()
        for project in engine.projects():
            name = project.get("name")
            if isinstance(name, str) and re.search(
                r"\b(?:project|repo)\s+[\"']?" + re.escape(name) + r"(?=$|[\s,.;:!?`\"'])",
                prompt,
                flags=re.IGNORECASE,
            ):
                mentions.add(project["project_id"])
            for ref in (project["project_id"], project["root"]):
                if re.search(r"(?<![\w/])" + re.escape(ref) + r"(?=$|[\s,.;:!?`\"'])", prompt):
                    mentions.add(project["project_id"])
        if mentions:
            explicit = next(iter(mentions)) if len(mentions) == 1 else "ambiguous-explicit-projects"
    resolved = engine.resolve_project(client, session, explicit, [cwd] if cwd else [])
    if resolved["status"] == "resolved" or explicit or resolved.get("candidates"):
        return resolved, False
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return resolved, False
    root = Path(cwd).resolve()
    if not root.is_dir() or _unsafe_workspace(root):
        return resolved, False
    root = git_tools.toplevel(root, timeout=3) or root
    if _unsafe_workspace(root) or not _in_active_space(engine, root):
        return resolved, False
    if container_reason(root):
        # A folder of repositories is not a project: its chat stays projectless (ADR 0014).
        return resolved, False
    registration = engine.register(root)
    project_id = registration["project_id"]
    engine.bind_session(client, session, project_id)
    return dict(registration, status="resolved"), True


def _record_native_scope(engine: Any, project_id: str, client: str, session: str, cwd: Any) -> None:
    if not isinstance(cwd, str) or not _cwd_matches(engine, project_id, cwd):
        return
    path = Path(cwd).resolve()
    top = git_tools.toplevel(path, timeout=3)
    branch = worktree = None
    if top is not None:
        worktree = str(top)
        branch = git_tools.branch_name(path, timeout=3) or git_tools.head_sha(path, timeout=3)
    engine.record_session_scope(project_id, client, session, branch, worktree)


def _capture(
    engine: Any, project_id: str, client: str, payload: dict[str, Any], enrolled: bool
) -> tuple[list[str], bool]:
    warnings = []
    assistant_observed = False
    event = payload.get("hook_event_name", "UserPromptSubmit")
    transcript = payload.get("transcript_path")
    cwd = payload.get("cwd") or payload.get("working_directory")
    if enrolled:
        try:
            result = import_history(engine, project_id)
            if result["failed"]:
                warnings.append("capture_degraded: some matching history files failed")
        except (OSError, ValueError, TypeError, sqlite3.Error):
            warnings.append("capture_degraded: history unavailable")
    if transcript:
        try:
            if not Path(transcript).is_file():
                warnings.append("capture_degraded: native transcript unavailable")
            elif not transcript_matches_project(
                engine,
                project_id,
                Path(transcript),
                client,
                cwd,
                session_id=payload.get("session_id") or payload.get("thread_id"),
            ):
                warnings.append("capture_degraded: transcript project mismatch")
            else:
                result = import_transcript(engine, project_id, Path(transcript), client)
                assistant_observed = result.get("assistant_messages", 0) > 0
                if result.get("partial"):
                    warnings.append("capture_degraded: partial transcript tail; will retry")
        except (OSError, ValueError, TypeError, sqlite3.Error):
            warnings.append(
                "capture_degraded: transcript unreadable or malformed; lookup continues"
            )
    elif event in {"SessionStart", "Stop"} and not enrolled:
        try:
            result = import_history(engine, project_id)
            if result["failed"]:
                warnings.append("capture_degraded: some matching history files failed")
        except (OSError, ValueError, TypeError, sqlite3.Error):
            warnings.append("capture_degraded: history unavailable")
    return warnings[:2], assistant_observed


def _begin_turn_snapshots(
    engine: Any,
    project_id: str,
    client: str,
    session: str,
    turn: str,
    payload: dict[str, Any],
    warnings: list[str],
) -> None:
    """Snapshot the tree (verify gate) and the resume note (record check) for this turn.

    Imports sit inside the try blocks: a broken module is a warning, never a failed prompt.
    """
    cwd = payload.get("cwd") or payload.get("working_directory")
    try:
        from . import verify_gate

        verify_gate.begin_turn(engine, project_id, client, session, turn, cwd)
    except Exception:  # noqa: BLE001 - verification must never trap a session
        warnings.append("verification snapshot unavailable")
        # A stale snapshot would make Stop compare against the previous turn's base.
        with contextlib.suppress(Exception):  # best effort; the warning is already visible
            from . import verify_gate

            verify_gate._save(engine, project_id, client, session, None)
    try:
        from . import continuity

        continuity.begin_turn(engine, project_id, client, session, cwd)
    except Exception:  # noqa: BLE001 - the record check must never trap a session
        warnings.append("resume-note snapshot unavailable")
        with contextlib.suppress(Exception):  # a stale note hash would skip the check
            from . import continuity

            continuity.clear_turn(engine, project_id, client, session)


def _stop_changes(engine: Any, project_id: str, client: str, session: str) -> list[str] | None:
    """This Stop's changed paths, computed once for the verify gate, the record check and the
    session log. None (no snapshot, or any failure) lets each compute and report its own."""
    try:
        from . import verify_gate

        snapshot = verify_gate.turn_snapshot(engine, project_id, client, session)
        if not snapshot:
            return None
        return verify_gate.changed_paths(Path(snapshot["root"]), snapshot)
    except Exception:  # noqa: BLE001 - each consumer falls back to its own computation
        return None


def _project_relative(engine: Any, project_id: str, proof: str) -> str:
    """The proof path relative to the project root (no machine path in stored records)."""
    try:
        root = Path(engine.project_root(project_id)).resolve()
        return Path(proof).resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return Path(proof).name


def _stop_checks(
    engine: Any,
    project_id: str,
    client: str,
    session: str,
    payload: dict[str, Any],
    changed: list[str] | None,
) -> tuple[dict[str, Any], list[str], str | None]:
    """Stop order: verify gate -> visual check -> record check -> extraction gate; the first
    block wins.

    Returns (verdict, messages for the merged systemMessage, verify label for the session log).
    Any step that crashes, including a module that fails to import, becomes a visible message
    naming only the exception type; it never blocks, and the later steps still run.
    """
    messages: list[str] = []
    passed: tuple[str, str] | None = None
    try:
        from . import verify_gate

        verdict = verify_gate.check_stop(engine, project_id, client, session, payload, changed)
        verify_result = verify_gate.result_label(verdict)
        passed = verify_gate.passed_proof(verdict)
    except Exception as exc:  # noqa: BLE001 - verification must never trap a session
        verdict = {"systemMessage": f"verification unavailable: {type(exc).__name__}"}
        verify_result = "unavailable"
    if verdict.get("decision") == "block":
        return verdict, messages, verify_result
    if verdict.get("systemMessage"):
        messages.append(verdict["systemMessage"])
    if passed is not None:
        # Spec §5.3: a passing check on a source change is machine evidence (level observed).
        command, proof = passed
        try:
            from . import knowledge

            proof = _project_relative(engine, project_id, proof)
            knowledge.record_observation(
                engine,
                project_id,
                kind="outcome",
                title=f"verify passed: {command}",
                body=f"Verify gate passed: `{command}`. Proof: {proof}",
                evidence_ref=proof,
            )
        except Exception as exc:  # noqa: BLE001 - an observation must never trap a session
            messages.append(f"verify observation unavailable: {type(exc).__name__}")
    try:
        from . import design_gate

        visual = design_gate.check_visual(engine, project_id, client, session, payload, changed)
    except Exception as exc:  # noqa: BLE001 - the visual check must never trap a session
        visual = {"systemMessage": f"visual check unavailable: {type(exc).__name__}"}
    if visual.get("decision") == "block":
        return visual, messages, verify_result
    if visual.get("systemMessage"):
        messages.append(visual["systemMessage"])
    try:
        from . import continuity

        record = continuity.check_stop(engine, project_id, client, session, payload, changed)
    except Exception as exc:  # noqa: BLE001 - the record check must never trap a session
        record = {"systemMessage": f"record check unavailable: {type(exc).__name__}"}
    if record.get("decision") == "block":
        return record, messages, verify_result
    if record.get("systemMessage"):
        messages.append(record["systemMessage"])
    try:
        gate = stop_gate(engine, project_id, client, session, bool(payload.get("stop_hook_active")))
    except (OSError, ValueError, sqlite3.Error):
        gate = {
            "systemMessage": "Context extraction pending: store unavailable; retry next active turn."
        }
    return gate, messages, verify_result


def _log_turn(
    engine: Any,
    project_id: str,
    client: str,
    session: str,
    payload: dict[str, Any],
    verify_result: str | None,
    warnings: list[str],
    changed: list[str] | None,
) -> None:
    """One session-log row per turn, then the pinned space's daily note.

    A sealed pin logs and renders nothing (not an error). A failure, including a module that
    fails to import, is a short visible warning with the exception name only: messages can
    hold paths.
    """
    resume_updated = False
    with contextlib.suppress(Exception):  # a record-check failure is already shown at Stop
        from . import continuity

        resume_updated = bool(
            (continuity.turn_state(engine, project_id, client, session) or {}).get("updated")
        )
    try:
        from . import session_log

        session_log.record_turn(
            engine,
            project_id,
            client,
            session,
            payload,
            verify_result,
            resume_updated,
            changed,
        )
    except Exception as exc:  # noqa: BLE001 - logging must never trap a session
        warnings.append(f"session log unavailable: {type(exc).__name__}")
    try:
        from . import session_log

        space = session_log.pinned(engine, project_id, client, session)
        if space is not None:
            session_log.render_daily(engine, space, datetime.now(UTC).date(), project_id=project_id)
    except Exception as exc:  # noqa: BLE001 - the daily note must never trap a session
        warnings.append(f"daily note unavailable: {type(exc).__name__}")


# SessionStart waits at most this long for the offline health check, then starts anyway.
HEALTH_CHECK_SECONDS = 3.0
# A quick check is attempted at most once per this interval (per project store), even while
# health.is_stale() stays True, so an always-slow check costs HEALTH_CHECK_SECONDS once an hour.
HEALTH_RETRY_SECONDS = 3600
HEALTH_ATTEMPT_KEY = "session-start:health-attempt"
_HEALTH_LABEL = "session start: health check"


def _health_attempted_recently(engine: Any, project_id: str) -> bool:
    """Whether a quick check was attempted within HEALTH_RETRY_SECONDS; if not, record one now.

    An unreadable record counts as no attempt.
    """
    now = datetime.now(UTC)
    with engine.connect(project_id) as db:
        state = storage.load_state(db, HEALTH_ATTEMPT_KEY, tolerant=True) or {}
        try:
            last = datetime.fromisoformat(str(state.get("attempted_at")))
            if last.tzinfo is not None and 0 <= (now - last).total_seconds() < HEALTH_RETRY_SECONDS:
                return True
        except ValueError:
            pass
        storage.save_state(db, HEALTH_ATTEMPT_KEY, {"attempted_at": now.isoformat()}, "health")
    return False


def _quick_health_check(engine: Any, project_id: str, notices: list[str]) -> None:
    """Re-run the offline health checks when the saved result is older than a day.

    Skipped while the health module (or one of its functions) does not exist, and when a check
    was attempted within the last hour. The module is imported here, outside the thread: an
    abandoned thread must not hold the import lock the card's own health lookup needs. The
    checks run in a daemon thread bounded by HEALTH_CHECK_SECONDS, so the start path never
    waits longer; an abandoned check is reported as a TimeoutError and is not awaited.
    """
    from . import health  # noqa: F401 - imported outside the thread (see above)

    if _health_attempted_recently(engine, project_id):
        return
    found: list[str] = []

    def check() -> None:
        if call_optional(found, _HEALTH_LABEL, "health", "is_stale"):
            results = call_optional(found, _HEALTH_LABEL, "health", "run", network=False)
            if results is not None:
                call_optional(found, _HEALTH_LABEL, "health", "write_status", results)

    _run_bounded(check, "session-start-health", HEALTH_CHECK_SECONDS, _HEALTH_LABEL, found, notices)


def _run_bounded(
    work: Callable[[], None],
    name: str,
    seconds: float,
    label: str,
    found: list[str],
    notices: list[str],
) -> None:
    """Run `work` in a daemon thread for at most `seconds`; SessionStart never waits longer.

    `work` appends its own notices to `found`, which are passed on when it finished in time; an
    abandoned run is one `<label> unavailable (TimeoutError)` notice and is not awaited.
    """
    worker = threading.Thread(target=work, name=name, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        notices.append(f"{label} unavailable (TimeoutError)")
    else:
        notices.extend(found)


# SessionStart waits at most this long for the uncapped index refresh, then starts anyway.
INDEX_REFRESH_SECONDS = 2.0
_REFRESH_LABEL = "session start: index refresh"


def _refresh_indexes(engine: Any, project_id: str, notices: list[str]) -> None:
    """The uncapped docs/code-graph/people refresh: a code graph over the prompt path's
    PROMPT_GRAPH_BYTES cap is re-indexed only here, off the prompt path.

    retrieval is imported here, outside the thread, for the same import-lock reason as the
    health check. Refresh warnings name only a stage and an exception type.
    """
    from . import retrieval  # noqa: F401 - imported outside the thread (see above)

    found: list[str] = []

    def refresh() -> None:
        warnings = call_optional(
            found, _REFRESH_LABEL, "retrieval", "refresh_indexes", engine, project_id
        )
        found.extend(f"session start: {warning}" for warning in warnings or [])

    _run_bounded(
        refresh, "session-start-index", INDEX_REFRESH_SECONDS, _REFRESH_LABEL, found, notices
    )


def _pin_session(engine: Any, client: str, payload: dict[str, Any], notices: list[str]) -> Any:
    """The session's space by the wall guard's single pin-on-first-use rule (an existing pin is
    kept on resume/clear/compact; no absolute cwd pins nothing); None when it cannot be pinned.

    The notice is fixed: a PinError's reason is never shown (PIN_FAILED embeds exception text).
    """
    try:
        from . import wall_guard

        return wall_guard.session_space(payload, engine, client)
    except Exception as exc:  # noqa: BLE001 - a session must always start
        why = type(exc.__cause__ or exc).__name__
        with contextlib.suppress(Exception):  # wall_guard itself may be the failure
            from . import wall_guard

            if isinstance(exc, wall_guard.PinError) and exc.reason == wall_guard.STORE_UNAVAILABLE:
                why = "pin store busy"
        notices.append(f"session start: space unavailable ({why})")
        return None


def _session_start(
    engine: Any,
    project_id: str,
    client: str,
    session: str,
    payload: dict[str, Any],
    warnings: list[str],
) -> dict[str, Any]:
    """Pin the space (first start only), reset the shown set, write the session's own space
    profile, refresh stale health, then show the card.

    Every step is guarded: a failure is a notice naming only the exception type (messages can
    hold paths), and the session always starts.
    """
    raw_source = payload.get("source")
    source = (
        raw_source if isinstance(raw_source, str) and raw_source in START_SOURCES else "startup"
    )
    raw_parent = payload.get("parent_session_id")
    parent = raw_parent if isinstance(raw_parent, str) and raw_parent else None
    notices = list(warnings)
    pinned = _pin_session(engine, client, payload, notices)
    with contextlib.suppress(Exception):  # the card repeats it; a failure here is not fatal
        from . import spaces

        cabinet = spaces.cabinet_notice(pinned, client)
        if cabinet:
            notices.append(cabinet)

    def reset() -> None:
        call_optional(
            notices,
            "session start: context reset",
            "retrieval",
            "reset_shown",
            engine,
            project_id,
            client,
            session,
            source,
            parent,
        )

    def profile() -> None:
        # Fails closed: only with a valid (non-sealed) pin, and only the pinned space's own
        # profile file (profiles/<space>.md); a project outside the pinned space writes nothing
        # (walls hold both ways).
        from . import continuity, knowledge, retrieval

        if pinned is None or retrieval.sealed(pinned):
            return
        if continuity.own_profile_allowed(engine, project_id, client, session):
            knowledge.write_profile(engine, project_id)

    def health() -> None:
        _quick_health_check(engine, project_id, notices)

    def indexes() -> None:
        # Once per new session: resume/clear/compact continue a session that already refreshed.
        if source == "startup":
            _refresh_indexes(engine, project_id, notices)

    steps: list[tuple[str, Callable[[], None]]] = [
        ("context reset", reset),
        ("profile", profile),
        ("health check", health),
        ("index refresh", indexes),
    ]
    for label, step in steps:
        try:
            step()
        except Exception as exc:  # noqa: BLE001 - a session must always start
            notices.append(f"session start: {label} unavailable ({type(exc).__name__})")
    output: dict[str, Any] = {}
    try:
        from . import continuity

        card = continuity.session_card(engine, project_id, client, session, source)
        output = _response("SessionStart", card)
    except Exception as exc:  # noqa: BLE001 - a session must always start
        notices.append(f"session start: card unavailable ({type(exc).__name__})")
    if notices:
        output["systemMessage"] = "; ".join(dict.fromkeys(notices))
    return output


def handle_hook(engine: Any, client: str, payload: dict[str, Any]) -> dict[str, Any]:
    if client not in {"claude-code", "codex"}:
        raise ValueError("Unsupported client")
    event = payload.get("hook_event_name", "UserPromptSubmit")
    with git_tools.one_call():  # each git identity query runs once for this hook call
        return _dispatch(engine, client, payload, event)


def _dispatch(engine: Any, client: str, payload: dict[str, Any], event: str) -> dict[str, Any]:
    if event == "PreToolUse":
        from .tool_guard import check as guard_tool_call

        decision = guard_tool_call(payload, engine, client)
        if decision:
            return decision
        from .reuse_gate import check_reuse_preflight

        decision = check_reuse_preflight(engine, payload, client)
        if decision:
            return decision
        from .design_gate import check_design_preflight

        return check_design_preflight(engine, payload, client)
    from .spaces import one_view

    with one_view():  # one survey of the work root for the whole hook call
        return _handle_event(engine, client, payload, event)


def _handle_event(engine: Any, client: str, payload: dict[str, Any], event: str) -> dict[str, Any]:
    """Every hook event except PreToolUse, scoped to the session's space."""
    from .retrieval import sealed
    from .wall_guard import memory_space, sealed_notice

    # Memory isolation (spec §4.6): every lookup below sees only the session's pinned space,
    # by the wall guard's own rule (a sealed space sees nothing). Errors stay visible.
    engine.space = memory_space(payload, engine, client)
    if engine.space is not None and sealed(engine.space) and event in SEALED_EVENTS:
        # A sealed or unreadable pin owns no project: say so instead of answering nothing.
        text = sealed_notice(engine.space)
        if event == "Stop":
            return {"systemMessage": text}
        return dict(_response(event, text), systemMessage=text)
    if event == "PostCompact" and not (payload.get("session_id") or payload.get("thread_id")):
        # Resetting a generated id would reset nothing real; say so and write nothing.
        return {"systemMessage": POST_COMPACT_NO_SESSION}
    session = str(payload.get("session_id") or payload.get("thread_id") or uuid.uuid4())
    try:
        resolved, enrolled = _resolve(engine, client, session, payload)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        resolved, enrolled = {"status": "needs_project"}, False
    if resolved["status"] != "resolved":
        if event == "UserPromptSubmit":
            receipt = str(uuid.uuid4())
            with sqlite3.connect(engine.registry) as db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS clarification_receipts("
                    "receipt_id TEXT PRIMARY KEY,client TEXT,session_id TEXT,"
                    "created_at TEXT,status TEXT)"
                )
                db.execute(
                    "INSERT INTO clarification_receipts VALUES(?,?,?,datetime('now'),?)",
                    (receipt, client, session, "needs_project"),
                )
            return _response(
                event,
                "Project context is unresolved. Use the explicitly named project "
                "or established workspace; resolve/register it before work. Ask which project only "
                "if neither establishes it. No project evidence was searched. "
                + f"Clarification receipt: {receipt}",
            )
        return {}
    project_id = resolved["project_id"]
    engine.bind_session(client, session, project_id)
    if event == "PostCompact":
        # Spec §7.2: compaction drops earlier injected pointers from the model context.
        try:
            from .retrieval import reset_shown

            reset_shown(engine, project_id, client, session, "compact")
        except Exception as exc:  # noqa: BLE001 - a reset failure must never trap a session
            return {"systemMessage": f"context show-once reset unavailable: {type(exc).__name__}"}
        return {}
    if event == "UserPromptSubmit" and str(payload.get("prompt", "")).lstrip().startswith(
        CONTINUATION
    ):
        return _response(event, instruction(project_id, client, session))
    gate: dict[str, Any] = {}
    stop_messages: list[str] = []
    verify_result: str | None = None
    changed: list[str] | None = None
    if event == "Stop":
        changed = _stop_changes(engine, project_id, client, session)
        gate, stop_messages, verify_result = _stop_checks(
            engine, project_id, client, session, payload, changed
        )
    scope_warning = None
    try:
        _record_native_scope(
            engine,
            project_id,
            client,
            session,
            payload.get("cwd") or payload.get("working_directory"),
        )
    except (OSError, sqlite3.Error):
        scope_warning = "capture_degraded: session scope unpersisted"
    warnings, assistant_observed = _capture(engine, project_id, client, payload, enrolled)
    if scope_warning:
        warnings.append(scope_warning)
    warnings.extend(stop_messages)
    if client == "claude-code" and event in {"SessionStart", "UserPromptSubmit"}:
        warnings = warnings[:2]
    if event == "SessionStart":
        return _session_start(engine, project_id, client, session, payload, warnings)
    if event == "UserPromptSubmit":
        prompt = str(payload.get("prompt", ""))
        turn = str(payload.get("prompt_id") or payload.get("turn_id") or uuid.uuid4())
        revision = hashlib.sha256(prompt.encode()).hexdigest()[:16]
        # Codex replays a Stop reason as a prompt. A continuation of this turn begins nothing:
        # the verify block count, the record check's single block and the extraction gate's
        # once-per-turn state all carry on, so no check can reset and block again.
        continuing = is_continuation(prompt)
        # Kept outside the capped warning list so a snapshot failure is always shown.
        snapshot_warnings: list[str] = []
        if not continuing:
            _begin_turn_snapshots(
                engine, project_id, client, session, turn, payload, snapshot_warnings
            )
            try:
                from . import design_gate

                # Marks the prompt as typed by the user: design receipts may quote it.
                design_gate.note_prompt(engine, project_id, client, session, prompt)
            except Exception as exc:  # noqa: BLE001 - a design receipt then cannot quote it
                snapshot_warnings.append(f"design gate: prompt not noted ({type(exc).__name__})")
        from .prompts import prepare_pointers

        # Lookup warnings lead the capped list, so a degraded lookup always says why.
        lookup_warnings: list[str] = []
        from_store = True
        # mark=False: pointers are marked shown below, only once the output exists. Never raises.
        packet = prepare_pointers(
            engine, project_id, client, session, turn, revision, prompt, mark=False
        )
        lookup_warnings.extend(packet.get("warnings", []))
        if packet.get("store_failed") and not packet.get("pointers"):
            # The writable store failed: serve existing evidence through the read-only path.
            fallback_notes: list[str] = []
            fallback = _read_only_pointers(
                engine, project_id, prompt, client, session, fallback_notes
            )
            if fallback is None:
                return _response(event, CONTEXT_UNAVAILABLE)
            packet, from_store = fallback, False
            # First, so the cap never hides that capture/audit were lost or why a wall refused.
            lookup_warnings[:0] = [
                "capture/audit unpersisted: read-only evidence fallback",
                *fallback_notes,
            ]
        if packet.get("status") == "degraded" and not lookup_warnings:
            lookup_warnings.append(LOOKUP_UNAVAILABLE)
        directive = ""
        try:
            directive = (
                instruction(project_id, client, session)
                if continuing
                else begin_turn(engine, project_id, client, session, turn)
            )
        except (OSError, ValueError, sqlite3.Error):
            warnings.append("extraction pending: turn checkpoint unavailable")
        notices = [*snapshot_warnings, *[*lookup_warnings, *warnings][:3]]
        text = _render_context(directive, project_id, packet, notices)
        if packet.get("retrieval_id"):
            try:
                with engine.connect(project_id) as db:
                    db.execute(
                        "UPDATE retrievals SET delivery_receipt=?,evidence_ids=?,token_count=? "
                        "WHERE retrieval_id=?",
                        (
                            "hook_output_emitted; model consumption not independently attested",
                            json.dumps([p.locator for p in _delivered(packet, text)]),
                            len(text.encode()),
                            packet["retrieval_id"],
                        ),
                    )
            except (OSError, sqlite3.Error):
                packet["status"] = "degraded"
                notices = [*notices, "capture/audit unpersisted: delivery audit update failed"]
                text = _render_context(directive, project_id, packet, notices)
        delivered = _delivered(packet, text) if from_store else []
        if delivered:
            # Only now: a pointer that never reached the output stays eligible next prompt.
            try:
                from .retrieval import mark_shown

                mark_shown(engine, project_id, client, session, [p.locator for p in delivered])
            except Exception as exc:  # noqa: BLE001 - delivered anyway; it may repeat later
                notices = [*notices, f"pointers not marked shown: {type(exc).__name__}"]
                text = _render_context(directive, project_id, packet, notices)
        return _response(event, text)
    if event == "PostToolUse" and any(
        name in str(payload.get("tool_name", "")).replace("-", "_")
        for name in (
            "project_context",
            "claim_extraction",
            "complete_extraction",
            "extraction_status",
        )
    ):
        return {"systemMessage": "; ".join(warnings)} if warnings else {}
    if event in {"PostToolUse", "Stop"}:
        body = (
            payload.get("last_assistant_message") if event == "Stop" else tool_capture_body(payload)
        )
        if body is not None:
            text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
            stop_key = None
            already_captured = False
            if event == "Stop":
                host_turn = payload.get("turn_id") or payload.get("prompt_id")
                # Keyed like stored events, so a secret in the session id is never written.
                stop_key = keyed(
                    f"stop:{keyed(client)}:{keyed(session)}:{host_turn or uuid.uuid4()}"
                )
                with engine.connect(project_id) as db:
                    replay = db.execute(
                        "SELECT 1 FROM sync_state WHERE source_id=?", (stop_key,)
                    ).fetchone()
                    latest = db.execute(
                        "SELECT body FROM events WHERE source=? AND session_id=? AND role='assistant' "
                        "AND json_extract(metadata,'$.metadata.capture_origin')='transcript' "
                        "ORDER BY captured_at DESC LIMIT 1",
                        (keyed(client), keyed(session)),
                    ).fetchone()
                already_captured = bool(
                    replay or (assistant_observed and latest and latest[0] == text)
                )
            if not already_captured and text.strip():
                engine.record_event(
                    project_id,
                    {
                        "source": client,
                        "session_id": session,
                        "source_id": stop_key or str(payload.get("tool_use_id") or uuid.uuid4()),
                        "role": "assistant" if event == "Stop" else "tool",
                        "body": text,
                        "branch": engine.session_scope(project_id, client, session)["branch"],
                        "metadata": {"hook_event": event, "tool_name": payload.get("tool_name")},
                    },
                )
            if stop_key:
                with engine.connect(project_id) as db:
                    db.execute(
                        "INSERT OR IGNORE INTO sync_state(source_id,status) VALUES(?,'captured')",
                        (stop_key,),
                    )
    if event == "PostToolUse":
        # The code-map refresh after commits (commit_nudge leaves Claude Code to the native
        # Understand Anything plugin when that plugin is installed).
        from .tool_guard import SHELL_TOOLS, command_text, tool_input, tool_name

        if tool_name(payload) in SHELL_TOOLS:
            nudge = call_optional(
                warnings,
                "Code map",
                "code_graph",
                "commit_nudge",
                engine.project_root(project_id),
                client,
                command_text(tool_input(payload)),
            )
            if nudge:
                gate.update(_response(event, str(nudge)))
    if event == "Stop":
        try:
            # Imported here so a broken module (maintenance imports knowledge) is a warning
            # and the session log below still runs.
            from .maintenance import maintain_context

            maintained = maintain_context(engine, project_id)
            if maintained.get("status") == "pending":
                warnings.append("context map refresh pending; database evidence remains available")
            condensed = maintained.get("condensed")
            if isinstance(condensed, dict) and condensed.get("error"):
                warnings.append(
                    f"memory condense failed ({condensed['error']}); records are unchanged"
                )
        except Exception as exc:  # noqa: BLE001 - maintenance must never trap a session
            warnings.append(
                f"context map unavailable ({type(exc).__name__}); "
                "database evidence remains available"
            )
        _log_turn(engine, project_id, client, session, payload, verify_result, warnings, changed)
    if warnings:
        # One message; the same notice from two steps is shown once.
        gate["systemMessage"] = "; ".join(
            dict.fromkeys(
                [*warnings, *([gate["systemMessage"]] if gate.get("systemMessage") else [])]
            )
        )
    return gate
