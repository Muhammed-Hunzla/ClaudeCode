"""Container folders (a plain folder of repositories) are never auto-enrolled, and a chat bound
to such a folder moves to the registered project it actually works in (ADR 0014)."""

import json
import subprocess
from pathlib import Path

import pytest
from helpers import git_init

from project_context import cli, design_gate, health, hooks, identity
from project_context.engine import Engine
from project_context.hooks import handle_hook


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


@pytest.fixture
def container(tmp_path):
    """A plain folder (not a repository) holding one git repository, like ~/Documents/GitHub."""
    folder = tmp_path / "GitHub"
    _repo(folder / "dashboard")
    return folder


# --- A: the container rule -------------------------------------------------------------------


def test_folder_with_a_child_repo_is_a_container(container):
    assert identity.container_reason(container)


def test_folder_with_a_grandchild_repo_is_a_container(tmp_path):
    _repo(tmp_path / "code" / "client" / "app")
    assert identity.container_reason(tmp_path / "code")


def test_plain_folder_without_repos_is_not_a_container(tmp_path):
    (tmp_path / "notes" / "drafts").mkdir(parents=True)
    assert identity.container_reason(tmp_path / "notes") is None


def test_scan_stops_at_depth_two_and_skips_hidden_and_node_modules(tmp_path):
    folder = tmp_path / "folder"
    _repo(folder / "a" / "b" / "too-deep")
    _repo(folder / ".hidden" / "repo")
    _repo(folder / "node_modules" / "pkg")
    assert identity.container_reason(folder) is None


def test_scan_reads_at_most_the_entry_limit_per_level(tmp_path, monkeypatch):
    folder = tmp_path / "folder"
    for index in range(5):
        (folder / f"plain-{index}").mkdir(parents=True)
    _repo(folder / "zz-repo")
    assert identity.container_reason(folder)
    monkeypatch.setattr(identity, "CONTAINER_SCAN_ENTRIES", 1)
    # With one entry per level the scan may miss the repository; it never reads more.
    seen = []
    real = identity.os.scandir

    def counting(path):
        seen.append(path)
        return real(path)

    monkeypatch.setattr(identity.os, "scandir", counting)
    identity.container_reason(folder)
    assert len(seen) <= 2


def test_a_repository_holding_repositories_is_a_project_not_a_container(container):
    subprocess.run(["git", "init", "-q", str(container)], check=True)
    assert identity.container_reason(container) is None


@pytest.mark.parametrize("name", ["", "Documents", "Desktop", "Downloads"])
def test_home_and_its_standard_folders_are_containers(name):
    folder = Path.home() / name
    folder.mkdir(exist_ok=True)
    assert identity.container_reason(folder.resolve())


def test_filesystem_root_is_a_container():
    assert identity.container_reason(Path("/"))


def test_registered_child_project_makes_a_container(tmp_path):
    folder = tmp_path / "folder"
    (folder / "child").mkdir(parents=True)
    assert identity.container_reason(folder) is None
    assert identity.container_reason(folder, [folder / "child"])
    assert identity.container_reason(folder, [folder]) is None  # itself is not a child


# --- A: auto-enrollment refuses containers ---------------------------------------------------


def _prompt(engine, cwd: Path, session: str = "s"):
    return handle_hook(
        engine,
        "codex",
        {"session_id": session, "cwd": str(cwd), "prompt": "hello"},
    )


@pytest.fixture
def trusted_tmp(monkeypatch):
    """tmp_path sits under the scratch roots, which are never enrolled; lift only that rule."""
    monkeypatch.setattr(hooks, "_unsafe_workspace", lambda path: False)


def test_container_chat_is_not_auto_enrolled(trusted_tmp, engine, container):
    _prompt(engine, container)
    assert engine.projects() == []
    assert not (container / ".project-memory").exists()


def test_home_chat_is_not_auto_enrolled_by_the_container_rule(trusted_tmp, engine):
    _prompt(engine, Path.home())
    assert engine.projects() == []


def test_real_repository_is_auto_enrolled(trusted_tmp, engine, container):
    repo = container / "dashboard"
    (repo / "src").mkdir()
    _prompt(engine, repo / "src")  # a subfolder enrolls its work-tree root
    assert [Path(p["root"]) for p in engine.projects()] == [repo.resolve()]


def test_explicit_register_of_a_container_works_with_a_warning(engine, container, tmp_path):
    result = engine.register(container)
    assert result["status"] == "registered" and "container" in result["warning"]
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "warning" not in engine.register(plain)


# --- B: open chats move to the nested project ------------------------------------------------


@pytest.fixture
def nested(engine, container):
    """The container registered (as the live incident did) and its repository registered."""
    parent = engine.register(container)["project_id"]
    child = engine.register(container / "dashboard")["project_id"]
    return engine, parent, child, container / "dashboard"


def test_new_chat_in_nested_repo_resolves_to_the_child(nested):
    engine, _, child, repo = nested
    assert engine.resolve_project("codex", "new", workspace_roots=[repo])["project_id"] == child


def test_stale_ancestor_binding_rebinds_to_the_child(nested):
    engine, parent, child, repo = nested
    engine.bind_session("codex", "s", parent)
    (repo / "src").mkdir()
    resolved = engine.resolve_project("codex", "s", workspace_roots=[repo / "src"])
    assert resolved["project_id"] == child
    # The binding itself moved: a follow-up without a workspace stays with the child.
    assert engine.resolve_project("codex", "s")["project_id"] == child


def test_hook_moves_an_open_container_chat_to_the_child(trusted_tmp, nested):
    engine, parent, child, repo = nested
    engine.bind_session("codex", "s", parent)
    _prompt(engine, repo)
    assert engine.resolve_project("codex", "s")["project_id"] == child


def test_ancestor_binding_stays_in_the_container_itself(nested):
    engine, parent, _, repo = nested
    engine.bind_session("codex", "s", parent)
    resolved = engine.resolve_project("codex", "s", workspace_roots=[repo.parent])
    assert resolved["project_id"] == parent


def test_unrelated_binding_is_untouched(nested, tmp_path):
    engine, _, _, repo = nested
    other_root = tmp_path / "other"
    other_root.mkdir()
    other = engine.register(other_root)["project_id"]
    engine.bind_session("codex", "s", other)
    assert engine.resolve_project("codex", "s", workspace_roots=[repo])["project_id"] == other


def test_bound_child_never_moves_up_to_the_parent(nested):
    engine, _, child, repo = nested
    engine.bind_session("codex", "s", child)
    resolved = engine.resolve_project("codex", "s", workspace_roots=[repo.parent])
    assert resolved["project_id"] == child


def test_explicit_reference_is_unchanged(nested):
    engine, parent, _, repo = nested
    resolved = engine.resolve_project("codex", "s", parent, workspace_roots=[repo])
    assert resolved["project_id"] == parent


# --- D: doctor flags registered containers ---------------------------------------------------


def test_doctor_flags_a_registered_container(health_home):
    engine = Engine()
    folder = health_home / "code"
    _repo(folder / "app")
    engine.register(folder / "app")
    assert health.run(["container_roots"])[0].ok
    parent = engine.register(folder)["project_id"]
    result = health.run(["container_roots"])[0]
    assert not result.ok
    assert "1 project" in result.detail
    assert "project-context retire" in result.fix
    # The fix works from any terminal: a container in another space needs --any-space.
    assert f"retire {parent} --any-space previews" in result.fix
    assert any(parent in path for path in result.paths)


def test_doctor_flags_a_container_of_registered_non_git_projects(health_home):
    engine = Engine()
    folder = health_home / "work"
    (folder / "notes").mkdir(parents=True)
    engine.register(folder)
    assert health.run(["container_roots"])[0].ok
    engine.register(folder / "notes")
    assert not health.run(["container_roots"])[0].ok


# --- B: only the session folder moves a chat, and the move follows it back (review C1) -------


def _pre_tool(engine, cwd: Path, tool: dict, session: str = "s"):
    payload = {"hook_event_name": "PreToolUse", "session_id": session, "cwd": str(cwd)}
    return handle_hook(engine, "codex", payload | tool)


def test_a_write_target_in_the_child_never_rebinds_the_chat(nested):
    engine, parent, _child, repo = nested
    engine.bind_session("codex", "s", parent)
    write = {"tool_name": "Write", "tool_input": {"file_path": str(repo / "f.py"), "content": "x"}}
    _pre_tool(engine, repo.parent, write)
    assert engine.resolve_project("codex", "s", workspace_roots=[repo.parent])["project_id"] == (
        parent
    )


def test_a_path_named_in_a_shell_command_never_rebinds_the_chat(nested):
    engine, parent, _child, repo = nested
    engine.bind_session("codex", "s", parent)
    (repo / "App.tsx").write_text("x\n")
    command = "grep x dashboard/App.tsx | tee n.txt"
    payload = {"hook_event_name": "PreToolUse", "session_id": "s", "cwd": str(repo.parent)}
    shell = {"tool_name": "Bash", "tool_input": {"command": command}}
    design_gate.check_design_preflight(engine, payload | shell, "codex")  # the design gate alone
    assert engine.resolve_project("codex", "s")["project_id"] == parent


def test_a_lookup_without_binding_changes_nothing(nested):
    engine, parent, child, repo = nested
    engine.bind_session("codex", "s", parent)
    looked = engine.resolve_project("codex", "s", workspace_roots=[repo], bind=False)
    assert looked["project_id"] == child
    assert engine.resolve_project("codex", "s")["project_id"] == parent


def test_the_moved_chat_follows_the_session_folder_back_to_the_ancestor(trusted_tmp, nested):
    engine, parent, child, repo = nested
    engine.bind_session("codex", "s", parent)
    _prompt(engine, repo)
    assert engine.resolve_project("codex", "s")["project_id"] == child
    _prompt(engine, repo.parent)  # back in the ancestor, outside the child
    assert engine.resolve_project("codex", "s")["project_id"] == parent
    _prompt(engine, repo)
    assert engine.resolve_project("codex", "s")["project_id"] == child


def test_a_folder_outside_the_family_keeps_the_moved_binding(nested, tmp_path):
    engine, parent, child, repo = nested
    engine.bind_session("codex", "s", parent)
    engine.resolve_project("codex", "s", workspace_roots=[repo])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert engine.resolve_project("codex", "s", workspace_roots=[elsewhere])["project_id"] == child


def test_an_explicit_bind_elsewhere_ends_the_family(nested, tmp_path):
    engine, parent, _child, repo = nested
    engine.bind_session("codex", "s", parent)
    engine.resolve_project("codex", "s", workspace_roots=[repo])
    other_root = tmp_path / "other"
    other_root.mkdir()
    other = engine.register(other_root)["project_id"]
    engine.bind_session("codex", "s", other)
    resolved = engine.resolve_project("codex", "s", workspace_roots=[repo.parent])
    assert resolved["project_id"] == other


# Task 9 (F): resolve from the MCP tool or the CLI moves a chat only for their own folder.


def test_caller_resolve_with_another_root_does_not_move_the_binding(repos, monkeypatch):
    e = repos.engine
    e.bind_session("codex", "chat", repos.ids["web"])
    nested = repos.folders["web"] / "pkg"
    git_init(nested)
    inner = e.register(nested, "pkg")["project_id"]
    monkeypatch.chdir(repos.folders["web"])
    answer = e.caller_resolve("codex", "chat", None, [str(nested)])
    assert answer["project_id"] == inner  # answered ...
    assert e.session_projects("codex", "chat") == [repos.ids["web"]]  # ... but not moved
    monkeypatch.chdir(nested)
    e.caller_resolve("codex", "chat", None, [str(nested)])  # the session folder itself moves
    assert e.session_projects("codex", "chat")[0] == inner


def test_mcp_and_cli_resolve_use_the_non_moving_resolve(repos, monkeypatch, mcp_tools, capsys):
    e = repos.engine
    e.bind_session("codex", "chat", repos.ids["web"])
    nested = repos.folders["web"] / "pkg"
    git_init(nested)
    e.register(nested, "pkg")
    monkeypatch.chdir(repos.folders["web"])
    tools = mcp_tools(e)
    tools["resolve_project"]("codex", "chat", None, [str(nested)])
    assert e.session_projects("codex", "chat") == [repos.ids["web"]]
    argv = ["--registry", str(repos.registry), "resolve", "--client", "codex", "--session", "chat"]
    assert cli.main([*argv, "--workspace", str(nested)]) == 0
    capsys.readouterr()
    assert Engine(repos.registry).session_projects("codex", "chat") == [repos.ids["web"]]


def test_cli_resolve_never_moves_a_chat_from_whatever_folder_it_runs_in(repos, monkeypatch, capsys):
    # Review 9 (M3): the CLI has no session folder; the agent's cd is not one. `bind` is the
    # explicit verb, so CLI resolve answers and never binds, even from the named folder.
    e = repos.engine
    e.bind_session("codex", "chat", repos.ids["web"])
    nested = repos.folders["web"] / "pkg"
    git_init(nested)
    inner = e.register(nested, "pkg")["project_id"]
    monkeypatch.chdir(nested)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(nested))
    argv = ["--registry", str(repos.registry), "resolve", "--client", "codex", "--session", "chat"]
    assert cli.main([*argv, "--workspace", str(nested)]) == 0
    assert json.loads(capsys.readouterr().out)["project_id"] == inner  # answered ...
    assert Engine(repos.registry).session_projects("codex", "chat") == [repos.ids["web"]]
    assert cli.main([*argv, "--project", "pkg"]) == 0  # an explicit ref binds nothing either
    capsys.readouterr()
    assert Engine(repos.registry).session_projects("codex", "chat") == [repos.ids["web"]]
