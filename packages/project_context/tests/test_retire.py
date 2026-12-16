"""`project-context retire`: unregister a project and move its store aside, never delete it."""

import json
import sqlite3
from contextlib import closing

import pytest

from project_context import cli, command_guard, operations, retire, slim


@pytest.fixture
def retiring(tmp_path, engine):
    """A project with one event and two bound sessions, an unrelated project with one, and a
    registered child project inside the first."""
    root = tmp_path / "folder"
    root.mkdir()
    project = engine.register(root)["project_id"]
    engine.record_event(project, {"source": "t", "source_id": "e1", "body": "billing notes"})
    engine.bind_session("codex", "s1", project)
    engine.bind_session("claude-code", "s2", project)
    (root / "child").mkdir()
    child = engine.register(root / "child")["project_id"]
    other_root = tmp_path / "other"
    other_root.mkdir()
    other = engine.register(other_root)["project_id"]
    engine.bind_session("codex", "s3", other)
    return engine, project, root, child, other


def _bindings(engine):
    with sqlite3.connect(engine.registry) as db:
        return sorted(db.execute("SELECT client,session_id,project_id FROM bindings").fetchall())


def test_preview_counts_and_changes_nothing(retiring):
    engine, project, root, child, _ = retiring
    before = _bindings(engine)
    result = retire.retire(engine, project)
    assert result["dry_run"] is True
    assert result["root"] == str(root.resolve())
    assert result["events"] == 1 and result["records"] == 0
    assert result["bindings"] == 2
    assert result["store_bytes"] > 0
    assert [c["project_id"] for c in result["child_projects"]] == [child]
    assert (root / ".project-memory/memory.sqlite").is_file()
    assert project in {p["project_id"] for p in engine.projects()}
    assert _bindings(engine) == before
    assert not (root / "_to_delete").exists()


def test_yes_backs_up_moves_the_store_and_unregisters(retiring):
    engine, project, root, child, other = retiring
    result = retire.retire(engine, project, dry_run=False)
    moved = root / "_to_delete"
    [retired] = list(moved.iterdir())
    assert retired.name.startswith("project-memory-retired-")
    assert result["moved_to"] == str(retired)
    # Moved, not deleted: the store and the backup taken first are both there.
    assert (retired / "memory.sqlite").is_file()
    assert result["backup"].startswith(str(retired / "backups"))
    assert (retired / "backups").is_dir() and any((retired / "backups").iterdir())
    assert not (root / ".project-memory").exists()
    # The retired store keeps its evidence.
    with closing(sqlite3.connect(retired / "memory.sqlite")) as db:
        assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    assert {p["project_id"] for p in engine.projects()} == {child, other}
    assert _bindings(engine) == [("codex", "s3", other)]
    assert result["bindings_removed"] == 2
    # TEST-CHANGE: this root is not a git repository, so retire adds no ignore line (review
    # M3); test_retiring_a_repository_ignores_the_trash_folder covers a repository.
    assert "/_to_delete/" not in (root / ".gitignore").read_text().splitlines()


def test_reregistering_the_root_gets_a_fresh_project(retiring):
    engine, project, root, _, _ = retiring
    retire.retire(engine, project, dry_run=False)
    assert engine.register(root)["project_id"] != project


def test_two_retirements_of_one_root_never_overwrite(retiring):
    engine, project, root, _, _ = retiring
    retire.retire(engine, project, dry_run=False)
    again = engine.register(root)["project_id"]
    retire.retire(engine, again, dry_run=False)
    assert len(list((root / "_to_delete").iterdir())) == 2


def test_failed_backup_changes_nothing(retiring, monkeypatch):
    engine, project, root, _, _ = retiring
    before = _bindings(engine)

    def broken(engine, project_id):
        raise OSError("disk full")

    monkeypatch.setattr(operations, "backup", broken)
    with pytest.raises(RuntimeError, match="retire changed nothing"):
        retire.retire(engine, project, dry_run=False)
    assert (root / ".project-memory/memory.sqlite").is_file()
    assert _bindings(engine) == before
    assert project in {p["project_id"] for p in engine.projects()}


def test_busy_store_is_refused_before_anything_changes(retiring):
    engine, project, root, _, _ = retiring
    holder = sqlite3.connect(root / ".project-memory/memory.sqlite")
    try:
        holder.execute("BEGIN IMMEDIATE")
        with pytest.raises(slim.StoreBusy, match="changed nothing"):
            retire.retire(engine, project, dry_run=False)
    finally:
        holder.rollback()
        holder.close()
    assert (root / ".project-memory/memory.sqlite").is_file()
    assert not (root / ".project-memory/backups").exists()


def test_cli_preview_then_apply(retiring, capsys):
    engine, project, _, _, _ = retiring
    common = ["--registry", str(engine.registry_dir)]
    assert cli.main(common + ["retire", project]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["dry_run"] is True
    assert "Preview (nothing changed)" in captured.err and "--yes" in captured.err
    assert f"run: project-context retire {project} --yes" in captured.err
    # A preview run with --any-space prints an apply command that still has it.
    assert cli.main(common + ["retire", project, "--any-space"]) == 0
    captured = capsys.readouterr()
    assert f"run: project-context retire {project} --any-space --yes" in captured.err
    assert cli.main(common + ["retire", project, "--yes", "--any-space"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["dry_run"] is False
    assert captured.err.startswith("Retired")
    assert cli.main(common + ["retire", project]) == 1  # gone from the registry


@pytest.mark.parametrize(
    "command",
    [
        "project-context retire 9925d7c9 --yes",
        "project-context retire 9925d7c9 --ye",
        "uv run project-context retire p --yes",
        "python -m project_context.cli retire p --yes",
        "echo --yes | xargs project-context retire p",
    ],
)
def test_agent_retire_with_yes_is_blocked(command):
    reason = command_guard.check_command(command)
    assert reason and "user" in reason and "retire" in reason


@pytest.mark.parametrize(
    "command", ["project-context retire 9925d7c9", "project-context search p 'retire --yes'"]
)
def test_agent_retire_preview_is_allowed(command):
    assert command_guard.check_command(command) is None


# --- review M1 and M3 ------------------------------------------------------------------------


def test_the_registry_row_is_gone_before_the_store_moves(retiring, monkeypatch):
    engine, project, root, _, _ = retiring
    real = type(root).rename
    seen = []

    def watching(self, target):
        if self.name == ".project-memory":
            seen.append(project in {p["project_id"] for p in engine.projects()})
        return real(self, target)

    monkeypatch.setattr(type(root), "rename", watching)
    retire.retire(engine, project, dry_run=False)
    assert seen == [False]  # no hook can resolve the project to a store that is moving


def test_a_failed_move_puts_the_registry_rows_back(retiring, monkeypatch):
    engine, project, root, _, _ = retiring
    before = _bindings(engine)
    engine.bind_session("codex", "s1", project)

    real = type(root).rename

    def broken(self, target):
        if self.name != ".project-memory":
            return real(self, target)  # the backup's own rename
        raise OSError("read-only folder")

    monkeypatch.setattr(type(root), "rename", broken)
    with pytest.raises(OSError, match="read-only"):
        retire.retire(engine, project, dry_run=False)
    assert project in {p["project_id"] for p in engine.projects()}
    assert _bindings(engine) == before
    assert (root / ".project-memory/memory.sqlite").is_file()


def test_retiring_a_non_repository_writes_no_gitignore(retiring):
    engine, project, root, _, _ = retiring
    (root / ".gitignore").unlink()  # register wrote one; a container may have none
    retire.retire(engine, project, dry_run=False)
    assert not (root / ".gitignore").exists()
    assert (root / "_to_delete").is_dir()


def test_retiring_a_repository_ignores_the_trash_folder(tmp_path, engine):
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".git").mkdir()
    project = engine.register(root)["project_id"]
    retire.retire(engine, project, dry_run=False)
    assert "/_to_delete/" in (root / ".gitignore").read_text().splitlines()
