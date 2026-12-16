import os
import pwd
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from project_context.engine import Engine


@pytest.fixture
def project_cwd(monkeypatch):
    """Run from a directory outside the temp roots.

    The command guard treats relative paths under a temp directory as disposable scratch,
    so a checkout that itself lives in /tmp would otherwise allow `rm -rf src`.
    """
    monkeypatch.chdir("/")


@pytest.fixture(autouse=True)
def isolated_spaces(monkeypatch, tmp_path_factory):
    """Keep the real HOME, ~/Work, ~/.project-context, cabinets and client folders out of tests."""
    from project_context import space_layout

    fake_home = tmp_path_factory.mktemp("home")
    # Installed upstream tool scripts (read-only) stay reachable; nothing else of the real HOME.
    real_skills = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".agents" / "skills"
    if real_skills.is_dir():
        (fake_home / ".agents").mkdir()
        (fake_home / ".agents" / "skills").symlink_to(real_skills, target_is_directory=True)
    monkeypatch.setenv("HOME", str(fake_home))
    # An in-process or child installer run records launchctl calls instead of reaching launchd.
    monkeypatch.setenv("PROJECT_CONTEXT_LAUNCHCTL_STUB", str(fake_home / "launchctl-stub.log"))
    empty = fake_home / "Work"
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(empty))
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "CLAUDE_PROJECT_DIR"):
        monkeypatch.delenv(name, raising=False)
    # register and retire regenerate company walls (review 9, I1): a test never starts the
    # real installer unless it points PROJECT_CONTEXT_INSTALLER at one itself.
    monkeypatch.setenv("PROJECT_CONTEXT_INSTALLER", str(fake_home / "no-installer.py"))


@pytest.fixture
def engine(tmp_path):
    """An engine over a fresh registry under the test's tmp_path."""
    return Engine(tmp_path / "registry")


@pytest.fixture
def store(tmp_path, engine):
    """The engine with one registered project: (engine, project_id)."""
    root = tmp_path / "project"
    root.mkdir()
    return engine, engine.register(root)["project_id"]


@pytest.fixture
def work_spaces(tmp_path, monkeypatch):
    """A temp HOME with ~/Work/{Acme,Beta,Personal} and a private scratch root."""
    from project_context import shell_words, space_layout

    home = tmp_path / "home"
    root = home / "Work"
    for folder, space_id, kind in (
        ("Acme", "acme", "company"),
        ("Beta", "beta", "company"),
        ("Personal", "personal", "personal"),
    ):
        (root / folder / "repo").mkdir(parents=True)
        (root / folder / space_layout.MARKER).write_text(
            space_layout.marker_text(space_id, folder, kind)
        )
    (home / "Documents").mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(root))
    # tmp_path itself is under the real scratch roots; use a private one so walls bite.
    monkeypatch.setattr(shell_words, "SCRATCH_ROOTS", (os.path.realpath(scratch),))
    return SimpleNamespace(
        home=home,
        root=root,
        acme=root / "Acme",
        beta=root / "Beta",
        personal=root / "Personal",
        scratch=scratch,
    )


@pytest.fixture
def mcp_tools(monkeypatch):
    """Register the MCP tools against a fake FastMCP and return them by name."""
    import sys
    import types

    def load(engine):
        tools = {}

        class FakeServer:
            def __init__(self, name):
                self.name = name

            def tool(self):
                def register(function):
                    tools[function.__name__] = function
                    return function

                return register

            def run(self, transport):
                return None

        module = types.ModuleType("mcp.server.fastmcp")
        module.FastMCP = FakeServer
        for name in ("mcp", "mcp.server"):
            monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
        monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", module)
        from project_context.mcp_server import serve

        serve(engine)
        return tools

    return load


def _git(root, *args):
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@e.st", "-c", "user.name=t", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def git():
    """Run git in a test repository with a fixed identity."""
    return _git


@pytest.fixture
def git_project(tmp_path):
    """A committed repository on `main` with src/, a CHANGELOG and an ignored memory folder."""
    root = (tmp_path / "proj").resolve()
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n")
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n")
    (root / ".gitignore").write_text(".project-memory/\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    engine = Engine(tmp_path / "registry")
    return engine, root, engine.register(root)["project_id"]


@pytest.fixture
def write_resume():
    """Write a resume-note body under the standard headings; the hook adds the header."""

    def write(root, goal="ship it", branch="main", extra=None):
        from project_context import continuity

        body = {"Goal": goal, "Done": "- wrote tests", "Next step": "run the suite"}
        body.update(extra or {})
        path = continuity.resume_path(root, branch)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "\n".join(f"## {heading}\n{body.get(heading, '')}\n" for heading in continuity.HEADINGS)
        )
        return path

    return write


@pytest.fixture
def read_only_store_during_lookup(monkeypatch):
    """Make the writable store fail only while the prompt hook's lookup runs.

    `engine.connect` raises "attempt to write a readonly database" inside
    prompts.prepare_pointers; the read-only path (storage.connect_read_only) still works.
    Returns the count of retrieval.read_only_search calls, so a test can prove the fallback ran.
    """
    import sqlite3

    from project_context import prompts, retrieval

    calls = {"read_only": 0}
    real_search = retrieval.read_only_search
    real_prepare = prompts.prepare_pointers

    def counted(*args, **kwargs):
        calls["read_only"] += 1
        return real_search(*args, **kwargs)

    def fail(_project_id):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    def prepare(engine, *args, **kwargs):
        real_connect = engine.connect
        engine.connect = fail
        try:
            return real_prepare(engine, *args, **kwargs)
        finally:
            engine.connect = real_connect

    monkeypatch.setattr(retrieval, "read_only_search", counted)
    monkeypatch.setattr(prompts, "prepare_pointers", prepare)
    return calls


@pytest.fixture
def fake_spaces(tmp_path, monkeypatch):
    """One personal space for continuity tests: patches the real P2 `spaces` lookups.

    Pins are recorded in `spaces.pins`. P3's real `retrieval.space_projects` then sees every
    registered project as personal, so the hooks' space scoping (Task 29) keeps them visible.
    """
    from project_context import spaces

    space = spaces.make_space("personal", "personal", tmp_path / "Work" / "Personal")
    pins: list[tuple[str, str]] = []

    def pin_space(engine, project, client, session, cwd):
        pins.append((client, session))
        return space

    monkeypatch.setattr(spaces, "pin_space", pin_space)
    monkeypatch.setattr(spaces, "pinned_space", lambda engine, project, client, session: space)
    monkeypatch.setattr(spaces, "space_for_path", lambda path: space)
    monkeypatch.setattr(spaces, "pins", pins, raising=False)
    return space, spaces


@pytest.fixture
def health_home(tmp_path, monkeypatch):
    """A throwaway HOME with both client config dirs, for health, doctor and self-test tests."""
    from project_context import space_layout

    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.delenv("PROJECT_CONTEXT_OFF", raising=False)
    # Undo the autouse isolated_spaces work root (Task 10): spaces live under this HOME's ~/Work.
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(home / "Work"))
    return home


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """Task 9 (ADR 0015): ~/Documents/GitHub as the work root, holding company folders Acme
    (web, api, docs) and Beta (app) beside personal repos mine and mine2; no Personal folder."""
    from helpers import git_init

    from project_context import shell_words, space_layout

    home = tmp_path / "home"
    root = home / "Documents" / "GitHub"
    for folder, space_id in (("Acme", "acme"), ("Beta", "beta")):
        (root / folder).mkdir(parents=True)
        (root / folder / space_layout.MARKER).write_text(space_layout.marker_text(space_id, folder))
    folders = {
        "web": root / "Acme" / "web",
        "api": root / "Acme" / "api",
        "docs": root / "Acme" / "docs",
        "beta": root / "Beta" / "app",
        "mine": root / "mine",
        "mine2": root / "mine2",
    }
    for folder in folders.values():
        git_init(folder)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(root))
    monkeypatch.setattr(shell_words, "SCRATCH_ROOTS", (os.path.realpath(scratch),))
    engine = Engine(tmp_path / "registry")
    ids = {
        name: engine.register(folder, f"{name}-app")["project_id"]
        for name, folder in folders.items()
    }
    return SimpleNamespace(
        home=home,
        root=root,
        folders=folders,
        ids=ids,
        engine=engine,
        registry=tmp_path / "registry",
    )
