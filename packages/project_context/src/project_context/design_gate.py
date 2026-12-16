"""Design gate: a user-approved design before the first screen-file write, and phone plus
desktop screenshots before a turn that changed screen files may finish.

PreToolUse (with reuse_gate, through the shared receipts.py pipeline): a write aimed at a
screen file inside a registered project needs a design receipt for the project that owns the
file (decided from its path alone), this client and session (a subagent may hold its own, or
inherits its parent session's). The receipt quotes the user's reply to the question asked
after the gate first blocked: the quote must appear in a prompt the user typed in this session
after that block, as captured by the prompt hook (prompts recorded through the MCP/CLI prepare
path, subagent hand-backs and task notifications do not count); a `user_choice` quote must name
the chosen option. Only operands of known shell writers count as written (shell_writes).

Stop (after verify_gate, on its changed paths and snapshot): a turn that changed screen files
needs a design receipt (only `BLOCKED:` waives it), then a visual-proof receipt recorded after
the last screen change (also for screen writes this session made into another project), a
`NOT CHECKED VISUALLY:` line or a `BLOCKED:` line; otherwise the assistant is sent back, at
most MAX_BLOCKS times in all. Receipts are workflow checkpoints, not proof that a design is good.
"""

import hashlib
import re
import time
import uuid
from pathlib import Path, PurePath
from typing import Any

from . import receipts, tool_guard, verify_gate
from .models import PROMPT_SOURCE_PREFIX, VERIFY_CONTINUATION, is_continuation, is_injected_context

DESIGN_COMMAND = "design-preflight"
VISUAL_COMMAND = "visual-proof"
_PROMPTS = "design-prompts"
_WRITES = "design-writes"
_BLOCKED_AT = "design-blocked"
_ELSEWHERE = "design-elsewhere"

SCREEN_SUFFIXES = frozenset(
    {".tsx", ".jsx", ".vue", ".svelte", ".astro", ".html", ".css", ".scss", ".sass", ".less"}
)
SCREEN_CONFIGS = ("tailwind.config.", "postcss.config.")
EXCLUDED_DIRS = frozenset(
    {
        *("node_modules", "dist", "build", ".next", "coverage"),
        *("__tests__", "tests", "test", ".project-memory", ".superpowers"),
    }
)
_EXCLUDED_NAME = re.compile(r"\.(?:test|spec|stories)\.")
# A labelled option: "A) Calm sidebar", "B. Dense grid", "(2) Hero", "3: Cards".
_LABELLED = re.compile(r"^\s*\(?([A-Za-z]|\d{1,2})[).:]\s+(\S.*)$")
# Host text that arrives as a prompt but was not typed by the user.
_NOT_USER = re.compile(r"<(agent-message|task-notification)\b.*?(?:</\1>|\Z)", re.DOTALL)
_TRUSTED_PROMPTS = 500
MIN_QUOTE_WORDS = 3
PHONE_MAX = 430
DESKTOP_MIN = 1024
_MIN_IMAGE_BYTES = 1024
_PIXEL_RATIO_MAX = 4  # a CSS width at device pixel ratio 1-4


def _screen_name(name: str) -> bool:
    name = name.lower()
    if _EXCLUDED_NAME.search(name):
        return False
    return PurePath(name).suffix in SCREEN_SUFFIXES or name.startswith(SCREEN_CONFIGS)


def is_screen_file(path: str, root: str | Path | None = None) -> bool:
    """Whether a path is a UI source file; exclusions are judged inside `root` when given."""
    item: PurePath = PurePath(path)
    if root is not None:
        try:
            item = Path(path).resolve().relative_to(Path(root).resolve())
        except ValueError:
            pass
    if any(part.lower() in EXCLUDED_DIRS for part in item.parts[:-1]):
        return False
    return _screen_name(item.name)


# --- trusted user prompts ---------------------------------------------------------------------


def _user_text(body: str) -> str:
    """The part of a prompt the user typed; host-injected text and hand-backs removed."""
    if is_injected_context(body) or is_continuation(body):
        return ""
    return _NOT_USER.sub(" ", body)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def note_prompt(engine: Any, project: str, client: str, session: str, prompt: str) -> None:
    """Called by the prompt hook only: mark this prompt's stored body as typed by the user,
    with the time it arrived (a design receipt quotes a reply that came after a block).

    The prompt event itself is recorded by prompts.prepare_pointers; an event recorded any
    other way (the MCP or CLI prepare and record paths an agent can call) has no mark.
    """
    from .ingest import stored_body

    if not _user_text(prompt).strip():
        return
    key = receipts.receipt_key(_PROMPTS, client, session)
    state = receipts.load_receipt(engine, project, key) or {}
    digest = _digest(stored_body(prompt, "user"))
    hashes = [h for h in state.get("hashes", []) if isinstance(h, str) and h != digest]
    hashes = (hashes + [digest])[-_TRUSTED_PROMPTS:]
    stored = state.get("at")
    seen: dict[str, Any] = stored if isinstance(stored, dict) else {}
    times = {h: seen[h] for h in hashes if isinstance(seen.get(h), int)}
    times[digest] = time.time_ns()
    receipts.save_receipt(engine, project, key, {"hashes": hashes, "at": times})


def _session_stores(engine: Any, project: str, client: str, session: str) -> list[str]:
    """The stores this session's prompts may sit in: the receipt's project, then the project
    the session is bound to and the one it moved from (a chat in A may design for B)."""
    stores = [project]
    for other in engine.session_projects(client, session):
        if other not in stores:
            stores.append(other)
    return stores


def _user_prompts(engine: Any, project: str, client: str, session: str, since: int) -> list[str]:
    """What the user typed in this session at or after `since` (ns), hook-marked only."""
    from .ingest import keyed_pair

    texts = []
    for store in _session_stores(engine, project, client, session):
        try:
            state = receipts.load_receipt(
                engine, store, receipts.receipt_key(_PROMPTS, client, session)
            )
            times = (state or {}).get("at")
            if not isinstance(times, dict):
                continue
            trusted = {h for h, at in times.items() if isinstance(at, int) and at >= since}
            if not trusted:
                continue
            with engine.connect(store) as db:
                rows = db.execute(
                    "SELECT body FROM events WHERE source=? AND session_id=? AND role='user' "
                    "AND source_id LIKE ? AND quarantined=0",
                    (*keyed_pair(client, session), PROMPT_SOURCE_PREFIX + "%"),
                ).fetchall()
        except ValueError:
            continue  # a bound project that is no longer registered
        texts += [_user_text(row[0]) for row in rows if _digest(row[0]) in trusted]
    return texts


def _note_block(engine: Any, project: str, client: str, session: str) -> None:
    """Remember when the design gate first blocked this session in this project."""
    key = receipts.receipt_key(_BLOCKED_AT, client, session)
    if receipts.load_receipt(engine, project, key) is None:
        receipts.save_receipt(engine, project, key, {"at": time.time_ns()})


def _blocked_at(engine: Any, project: str, client: str, session: str) -> int | None:
    state = receipts.load_receipt(
        engine, project, receipts.receipt_key(_BLOCKED_AT, client, session)
    )
    at = (state or {}).get("at")
    return at if isinstance(at, int) else None


def _normal(text: str) -> str:
    return " ".join(text.split())


def _label(option: str) -> tuple[str | None, str]:
    """("B", "Calm sidebar") for "B) Calm sidebar"; (None, option) for an unlabelled option."""
    match = _LABELLED.match(option)
    return (match[1], match[2]) if match else (None, option)


def _names_choice(quote: str, options: list[str], chosen: str) -> bool:
    """Whether the user's words name the chosen option: its text (case and spacing ignored)
    or, when every option is labelled ("A) ...", "2. ..."), its label ("B", "option B")."""
    label, text = _label(chosen)
    if _normal(text).lower() in _normal(quote).lower():
        return True
    if label is None or any(_label(option)[0] is None for option in options):
        return False
    mark = re.escape(label)
    if re.search(rf"(?i)(?:\b(?:option|choice|variant|number|no\.?)\s*|#\s*)\(?{mark}\b", quote):
        return True
    if re.search(rf"(?i)(?:^|\s)\(?{mark}\)(?!\w)", quote):
        return True
    if _normal(quote).strip(" .!").lower() == label.lower():
        return True
    # A lone "A" or "I" is an English word, not a pick; other labels may stand alone.
    return label.lower() not in {"a", "i"} and bool(
        re.search(rf"(?i)(?<![\w'-]){mark}(?![\w'-])", quote)
    )


def _check_quote(
    engine: Any, project: str, client: str, session: str, quote: Any, decision: dict[str, Any]
) -> str:
    if not isinstance(quote, str) or not quote.strip():
        raise ValueError("decision.user_quote is required: the user's own words, copied exactly")
    normal = _normal(quote)
    if len(normal) > 1000:
        raise ValueError("decision.user_quote must be at most 1000 characters")
    since = _blocked_at(engine, project, client, session)
    if since is None:
        raise ValueError(
            "No design question is pending: the design gate has not blocked a screen-file "
            "write in this session of this project. A design receipt quotes the user's reply "
            "to the question you ask after the block."
        )
    texts = [_normal(text) for text in _user_prompts(engine, project, client, session, since)]
    whole = decision["kind"] == "user_choice" and normal in texts  # a reply such as "B"
    if len(normal.split()) < MIN_QUOTE_WORDS and not whole:
        raise ValueError(
            f"decision.user_quote must be at least {MIN_QUOTE_WORDS} words of the user's "
            "message, or the user's whole reply when it is shorter"
        )
    if not any(normal in text for text in texts):
        raise ValueError(
            "decision.user_quote was not found in any message the user typed in this session "
            "after the design gate blocked. Ask the user now, end your turn, and copy their "
            "reply exactly (3 or more words in a row, or the whole reply); their earlier "
            "request, subagent hand-backs, task notifications and your own text do not count."
        )
    if decision["kind"] == "user_choice" and not _names_choice(
        normal, decision["options"], decision["chosen"]
    ):
        raise ValueError(
            "decision.user_quote must name the chosen option: its text, or its label "
            '(such as "B" or "option B") when the options are labelled'
        )
    return normal


def _check_decision(decision: Any) -> dict[str, Any]:
    if not isinstance(decision, dict) or decision.get("kind") not in {"user_choice", "user_spec"}:
        raise ValueError('decision.kind must be "user_choice" or "user_spec"')
    if decision["kind"] == "user_spec":
        return {"kind": "user_spec"}
    options = decision.get("options")
    if (
        not isinstance(options, list)
        or not 2 <= len(options) <= 5
        or any(not isinstance(o, str) or not o.strip() or len(o) > 300 for o in options)
        or len({_normal(o) for o in options}) != len(options)
    ):
        raise ValueError("decision.options must list 2-5 distinct short options shown to the user")
    chosen = decision.get("chosen")
    if chosen not in options:
        raise ValueError("decision.chosen must be one of decision.options")
    return {"kind": "user_choice", "options": options, "chosen": chosen}


def record_design(
    engine: Any,
    project: str,
    client: str,
    session_id: str,
    design_reference: str,
    decision: dict[str, Any],
    agent_id: str | None = None,
) -> dict[str, Any]:
    """Validate and save a design receipt (the `design-preflight` CLI)."""
    receipts.check_client(client, session_id)
    receipts.check_agent_id(agent_id)
    if not isinstance(design_reference, str) or not 20 <= len(design_reference.strip()) <= 4000:
        raise ValueError(
            "design_reference must say what UI/UX Pro Max recommended (20-4000 characters)"
        )
    checked = _check_decision(decision)
    checked["user_quote"] = _check_quote(
        engine, project, client, session_id, decision.get("user_quote"), checked
    )
    receipt = {
        "receipt_id": str(uuid.uuid4()),
        "agent_id": agent_id,
        "design_reference": design_reference.strip(),
        "decision": checked,
    }
    key = receipts.receipt_key(DESIGN_COMMAND, client, session_id, agent_id)
    receipts.save_receipt(engine, project, key, receipt)
    return receipt


def _design_receipt(
    engine: Any, project: str, client: str, session: str, agent: str | None
) -> dict[str, Any] | None:
    """A subagent's own receipt, or the session's: the user's design choice in this session
    covers the subagents the parent delegates to (reuse_gate likewise lets a session receipt
    cover subagents). The session receipt lasts for the rest of the session."""
    if agent:
        own = receipts.load_receipt(
            engine, project, receipts.receipt_key(DESIGN_COMMAND, client, session, agent)
        )
        if own is not None and own.get("agent_id") == agent:
            return own
    key = receipts.receipt_key(DESIGN_COMMAND, client, session)
    return receipts.load_receipt(engine, project, key)


def _any_design(engine: Any, project: str, client: str, session: str) -> bool:
    """Whether the session, or any of its subagents, holds a design receipt (Stop)."""
    key = receipts.receipt_key(DESIGN_COMMAND, client, session)
    with engine.connect(project) as db:
        row = db.execute(
            "SELECT 1 FROM sync_state WHERE source_id=? OR source_id LIKE ? ESCAPE '\\' LIMIT 1",
            (key, key.replace("%", r"\%").replace("_", r"\_") + r":agent:%"),
        ).fetchone()
    return row is not None


def _echo(receipt: dict[str, Any]) -> str:
    decision = receipt.get("decision") or {}
    what = (
        f'option "{decision.get("chosen")}"'
        if decision.get("kind") == "user_choice"
        else "the user's exact design"
    )
    quote = str(decision.get("user_quote", ""))
    quote = quote if len(quote) <= 160 else quote[:157] + "..."
    return f'Design receipt used: {what}, quoting the user: "{quote}".'


def _note_write(engine: Any, project: str, client: str, session: str, receipt_id: str) -> bool:
    """Record an allowed screen write; True when this receipt was already shown once."""
    key = receipts.receipt_key(_WRITES, client, session)
    state = receipts.load_receipt(engine, project, key) or {}
    shown = state.get("shown") == receipt_id
    receipts.save_receipt(engine, project, key, {"at": time.time_ns(), "shown": receipt_id})
    return shown


def _note_elsewhere(engine: Any, home: str, project: str, client: str, session: str) -> None:
    """In the session's own project, remember a screen write into another project this turn,
    so Stop asks for that project's visual proof too."""
    snapshot = verify_gate.turn_snapshot(engine, home, client, session) or {}
    key = receipts.receipt_key(_ELSEWHERE, client, session)
    state = receipts.load_receipt(engine, home, key) or {}
    if state.get("turn") != snapshot.get("turn"):
        state = {"turn": snapshot.get("turn"), "projects": []}
    if project not in state["projects"]:
        state["projects"] = [*state["projects"], project]
        receipts.save_receipt(engine, home, key, state)


def _screen_owners(engine: Any, payload: dict[str, Any]) -> dict[str, tuple[Path, list[str]]]:
    """Screen files this call writes, grouped by the registered project that owns each path
    (decided from the path alone; a projectless location is not gated)."""
    owners: dict[str, tuple[Path, list[str]]] = {}
    for target in receipts.write_targets(payload, receipts.cwd_of(payload)):
        if not _screen_name(PurePath(target).name):
            continue
        owner = engine.owner_of(target)
        if owner is None:
            continue
        root = Path(owner["root"]).resolve()
        if is_screen_file(target, root):
            owners.setdefault(owner["project_id"], (root, []))[1].append(target)
    return owners


def _design_template(client: str, session: str, agent: str | None) -> dict[str, Any]:
    args: dict[str, Any] = {
        "client": client,
        "session_id": session,
        "design_reference": "What UI/UX Pro Max recommended for this screen "
        "(style, palette, type scale, layout)",
        "decision": {
            "kind": "user_choice",
            "options": ["A) first option shown to the user", "B) second option shown to the user"],
            "chosen": "the option the user picked, copied from options",
            "user_quote": "the user's reply, copied exactly",
        },
    }
    if agent:
        args["agent_id"] = agent
    return args


def _design_steps(project: str, client: str, session: str, agent: str | None) -> str:
    """How to get a design receipt; shared by the PreToolUse denial and the Stop send-back."""
    return (
        "1) Consult the ui-ux-pro-max skill (UI/UX Pro Max) for this screen. 2) Ask the user: "
        "show 2-3 concrete options, or ask them to confirm the exact design, then end your "
        "turn and wait for their reply. 3) After they reply, run this CLI command with REAL "
        "values, quoting their reply: "
        + receipts.cli_command(DESIGN_COMMAND, project, _design_template(client, session, agent))
        + ' . For an exact design they gave, use "decision": {"kind": "user_spec", '
        '"user_quote": "<their reply>"}. user_quote must be copied from a message the user '
        "typed after this block (their original request does not count); for user_choice it "
        'must name the chosen option (its text, or its label such as "B"). The receipt lasts '
        "for the rest of this session. "
        + ("You are a subagent: keep agent_id in the command. " if agent else "")
        + "Do not bypass the checkpoint; follow premium-design.md."
    )


def check_design_preflight(engine: Any, payload: dict[str, Any], client: str) -> dict[str, Any]:
    if not receipts.may_write(payload):
        return {}
    owners = _screen_owners(engine, payload)
    if not owners:
        return {}
    session = tool_guard.session_id(payload)
    agent = receipts.subagent_id(payload)
    approved = []
    for project, (root, screens) in owners.items():
        receipt = _design_receipt(engine, project, client, session, agent)
        if receipt is None:
            _note_block(engine, project, client, session)
            names = ", ".join(Path(t).resolve().relative_to(root).as_posix() for t in screens[:5])
            return tool_guard.deny(
                f"Design receipt missing for project {project} in this session: screen files "
                f"({names}) need a design the user approved before the first write. "
                + _design_steps(project, client, session, agent)
            )
        approved.append((project, receipt))
    cwd = receipts.cwd_of(payload)
    home = engine.resolve_project(
        client, session, payload.get("project_ref"), [cwd] if cwd else [], bind=False
    ).get("project_id")
    notes = []
    for project, receipt in approved:
        if not _note_write(engine, project, client, session, str(receipt.get("receipt_id"))):
            notes.append(_echo(receipt))
        if home and project != home:
            _note_elsewhere(engine, home, project, client, session)
    return {"systemMessage": " ".join(notes)} if notes else {}


# --- visual proof -----------------------------------------------------------------------------


def _changed_screens(root: Path, snapshot: dict[str, Any], changed: list[str] | None) -> list[str]:
    if changed is None:
        changed = verify_gate.changed_paths(root, snapshot)
    return [path for path in changed if is_screen_file(path)]


def _last_change(
    engine: Any, project: str, client: str, session: str, root: Path, screens: list[str]
) -> int:
    """Nanosecond time of the session's last screen change: the latest allowed screen write
    the PreToolUse gate saw, or the newest mtime of a changed screen file (shell edits)."""
    writes = receipts.load_receipt(engine, project, receipts.receipt_key(_WRITES, client, session))
    times = [int(writes["at"])] if writes and isinstance(writes.get("at"), int) else []
    for path in screens:
        try:
            times.append((root / path).stat().st_mtime_ns)
        except OSError:
            continue  # deleted: only the recorded write time counts
    return max(times, default=0)


def _image_kind(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def _check_screenshots(screenshots: Any) -> list[tuple[Path, int]]:
    if not isinstance(screenshots, list) or not 1 <= len(screenshots) <= 12:
        raise ValueError("screenshots must list 2-12 {path, width} entries")
    shots = []
    for shot in screenshots:
        path, width = (shot.get("path"), shot.get("width")) if isinstance(shot, dict) else (0, 0)
        if (
            not isinstance(path, str)
            or not path.strip()
            or isinstance(width, bool)
            or not isinstance(width, int)
            or not 200 <= width <= 10000
        ):
            raise ValueError("Each screenshot needs a path and an integer width in CSS pixels")
        shots.append((Path(path).expanduser(), width))
    widths = [width for _path, width in shots]
    missing = [
        label
        for label, ok in (
            (f"phone width (<= {PHONE_MAX} px, e.g. 375)", any(w <= PHONE_MAX for w in widths)),
            (
                f"desktop width (>= {DESKTOP_MIN} px, e.g. 1280)",
                any(w >= DESKTOP_MIN for w in widths),
            ),
        )
        if not ok
    ]
    if missing:
        raise ValueError("Screenshots missing at " + " and ".join(missing))
    return shots


def record_visual_proof(
    engine: Any, project: str, client: str, session_id: str, screenshots: list[dict[str, Any]]
) -> dict[str, Any]:
    """Validate and save phone and desktop screenshots (the `visual-proof` CLI)."""
    receipts.check_client(client, session_id)
    shots = _check_screenshots(screenshots)
    snapshot = verify_gate.turn_snapshot(engine, project, client, session_id)
    # Without a snapshot (screen files written from a chat in another project) the last
    # allowed screen write counts.
    last = _last_change(engine, project, client, session_id, Path("."), [])
    if snapshot:
        root = Path(snapshot["root"])
        screens = _changed_screens(root, snapshot, None)
        last = _last_change(engine, project, client, session_id, root, screens)
    seen: set[str] = set()
    saved = []
    for path, width in shots:
        if not path.is_absolute():
            raise ValueError(f"Screenshot path must be absolute: {path}")
        if not path.is_file():
            raise ValueError(f"Screenshot does not exist: {path}")
        info = path.stat()
        if info.st_size <= _MIN_IMAGE_BYTES:
            raise ValueError(f"Screenshot is smaller than 1 KB: {path}")
        data = path.read_bytes()
        kind = _image_kind(data[:16])
        if kind is None:
            raise ValueError(f"Screenshot is not a PNG, JPEG or WebP image: {path}")
        if info.st_mtime_ns <= last:
            raise ValueError(
                f"Screenshot is older than the last screen-file change: {path}. "
                "Take it again after the change."
            )
        digest = hashlib.sha256(data).hexdigest()
        if digest in seen:
            raise ValueError(f"The same image is listed twice: {path}")
        seen.add(digest)
        if kind == "png" and data[12:16] == b"IHDR":
            pixels = int.from_bytes(data[16:20], "big")
            if not width <= pixels <= width * _PIXEL_RATIO_MAX:
                raise ValueError(
                    f"Screenshot {path} is {pixels} pixels wide; a {width} px screenshot is "
                    f"{width}-{width * _PIXEL_RATIO_MAX} pixels (take full-viewport screenshots)"
                )
        saved.append({"path": str(path), "width": width, "sha256": digest})
    receipt = {
        "receipt_id": str(uuid.uuid4()),
        "turn": snapshot.get("turn") if snapshot else None,
        "recorded_at": time.time_ns(),
        "screenshots": saved,
    }
    receipts.save_receipt(
        engine, project, receipts.receipt_key(VISUAL_COMMAND, client, session_id), receipt
    )
    return receipt


_NOT_CHECKED = re.compile(r"(?m)^[ \t]*NOT CHECKED VISUALLY:[ \t]*(\S.*)$")
_BLOCKED = re.compile(r"(?m)^\s*BLOCKED:\s*\S")


def _elsewhere(
    engine: Any, project: str, client: str, session: str, snapshot: dict[str, Any]
) -> list[str]:
    """Other projects this session wrote screen files into during this turn."""
    state = receipts.load_receipt(
        engine, project, receipts.receipt_key(_ELSEWHERE, client, session)
    )
    if not state or state.get("turn") != snapshot.get("turn"):
        return []
    return [p for p in state.get("projects", []) if isinstance(p, str) and p != project]


def _proof_after(
    engine: Any, project: str, client: str, session: str, last: int, turn: Any = None
) -> dict[str, Any] | None:
    """The session's visual proof in `project` if recorded at or after `last` (and, for the
    project the turn runs in, during this turn)."""
    proof = receipts.load_receipt(
        engine, project, receipts.receipt_key(VISUAL_COMMAND, client, session)
    )
    if not proof or int(proof.get("recorded_at") or 0) < last:
        return None
    if turn is not None and proof.get("turn") != turn:
        return None
    return proof


def _send_back(
    engine: Any,
    project: str,
    client: str,
    session: str,
    snapshot: dict[str, Any],
    reason: str,
    gave_up: str,
) -> dict[str, Any]:
    """Block Stop with `reason`, sharing one cap (MAX_BLOCKS) for design and visual reminders;
    past the cap, report `gave_up` instead."""
    blocks = int(snapshot.get("visual_blocks") or 0)
    if blocks >= verify_gate.MAX_BLOCKS:
        return {"systemMessage": f"After {verify_gate.MAX_BLOCKS} reminders: {gave_up}"}
    snapshot["visual_blocks"] = blocks + 1
    verify_gate._save(engine, project, client, session, snapshot)
    return {"decision": "block", "reason": VERIFY_CONTINUATION + reason}


def check_visual(
    engine: Any,
    project: str,
    client: str,
    session: str,
    payload: dict[str, Any],
    changed: list[str] | None = None,
) -> dict[str, Any]:
    """The Stop verdict for screen changes; `changed` is this Stop's changed_paths if known."""
    snapshot = verify_gate.turn_snapshot(engine, project, client, session)
    if not snapshot:
        return {}
    root = Path(snapshot["root"])
    screens = _changed_screens(root, snapshot, changed)
    others = _elsewhere(engine, project, client, session, snapshot)
    if not screens and not others:
        return {}
    message = str(payload.get("last_assistant_message") or "")
    if _BLOCKED.search(message):
        return {}  # the verify gate reports BLOCKED
    names = ", ".join(screens[:5]) + (" ..." if len(screens) > 5 else "")
    if screens and not _any_design(engine, project, client, session):
        # Shell writes the PreToolUse gate could not place still need the user's design.
        _note_block(engine, project, client, session)
        return _send_back(
            engine,
            project,
            client,
            session,
            snapshot,
            f"Screen files changed this turn without a design the user approved: {names}. "
            + _design_steps(project, client, session, None)
            + " While you wait for the user's reply, end your turn with a line starting "
            "'BLOCKED: waiting for the user's design choice'. 'NOT CHECKED VISUALLY:' does not "
            "replace the design receipt.",
            f"screen files changed ({names}) without a design receipt; tell the user the "
            "design was not approved by them.",
        )
    reason = _NOT_CHECKED.search(message)
    if reason:
        return {"systemMessage": "Not checked visually (assistant): " + reason[1].strip()[:300]}
    checked: list[str] = []
    missing: list[tuple[str, str]] = []
    if screens:
        last = _last_change(engine, project, client, session, root, screens)
        proof = _proof_after(engine, project, client, session, last, snapshot.get("turn"))
        if proof:
            widths = ", ".join(str(shot.get("width")) for shot in proof.get("screenshots", []))
            checked.append(f"screenshots at {widths} px")
        else:
            missing.append((project, names))
    for other in others:
        last = _last_change(engine, other, client, session, Path("."), [])
        if _proof_after(engine, other, client, session, last):
            checked.append(f"project {other} checked")
        else:
            missing.append((other, f"screen files in project {other}"))
    if not missing:
        return {"systemMessage": "Visually checked: " + "; ".join(checked) + "."}
    template = {
        "client": client,
        "session_id": session,
        "screenshots": [
            {"path": "/absolute/path/phone.png", "width": 375},
            {"path": "/absolute/path/desktop.png", "width": 1280},
        ],
    }
    what = "; ".join(label for _project, label in missing)
    commands = " ; ".join(
        receipts.cli_command(VISUAL_COMMAND, target, template) for target, _label in missing
    )
    return _send_back(
        engine,
        project,
        client,
        session,
        snapshot,
        f"Screen files changed this turn without a visual check: {what}. Open the page and "
        "take screenshots at phone width (375 px) and desktop width (1280 px or wider) with "
        "Playwright or the browser tools, look at them, then record them: "
        + commands
        + " . If it cannot be checked, add a line starting 'NOT CHECKED VISUALLY:' with the "
        "reason; start a line with 'BLOCKED:' if the task cannot be finished.",
        f"not checked visually: screen files changed ({what}) without phone and desktop "
        "screenshots; tell the user the UI was not checked in a browser.",
    )
