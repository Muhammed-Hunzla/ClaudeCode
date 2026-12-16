"""Setup shared by several test modules (conftest.py holds the fixtures)."""

import subprocess
import uuid

from project_context.engine import Engine
from project_context.hooks import handle_hook
from project_context.models import LOOKUP_START


def make_engine(tmp_path):
    """An engine over a fresh registry with one registered project: (engine, project_id, root)."""
    root = tmp_path / "project"
    root.mkdir()
    engine = Engine(tmp_path / "registry")
    return engine, engine.register(root)["project_id"], root


def ask(engine, root, prompt, client="codex", session="s", turn="t"):
    """Submit a prompt through the hook and return the context text the client would inject."""
    payload = {
        "hook_event_name": "UserPromptSubmit",
        "session_id": session,
        "turn_id": turn,
        "cwd": str(root),
        "prompt": prompt,
    }
    return handle_hook(engine, client, payload)["hookSpecificOutput"]["additionalContext"]


def pointer_lines(text):
    """The `- ` pointer lines of an injected lookup block (empty when there is none)."""
    if LOOKUP_START not in text:
        return []
    return [line for line in text.split(LOOKUP_START, 1)[1].splitlines() if line.startswith("- ")]


def git_init(root):
    """An empty git repository at root (parents created)."""
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)


def add_event(engine, project, text):
    """Record one user event in project; returns its event id."""
    return engine.record_event(
        project,
        {
            "source": "codex",
            "session_id": "seed",
            "source_id": uuid.uuid4().hex,
            "role": "user",
            "body": text,
        },
    )["event_id"]


def run_hook(engine, event, cwd, session="s1", client="codex", **fields):
    """Run one hook event for a session working in cwd."""
    payload = {"hook_event_name": event, "session_id": session, "cwd": str(cwd), **fields}
    return handle_hook(engine, client, payload)


def prompt_context(engine, cwd, prompt, session="s1"):
    """The context a prompt in cwd gets through the hook."""
    out = run_hook(engine, "UserPromptSubmit", cwd, session, prompt=prompt)
    return out["hookSpecificOutput"]["additionalContext"]
