"""The developer tool tools/tune_context_gate.py, loaded by path (it is not part of the package)."""

import hashlib
import importlib.util
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from project_context import models
from project_context.engine import Engine

TOOL = Path(__file__).resolve().parents[1] / "tools" / "tune_context_gate.py"
REAL = "How should the pointer gate treat questions about the storage schema migration?"


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("tune_context_gate", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def add_prompt(engine, project, number, body, source="claude-code"):
    engine.record_event(
        project,
        {
            "source": source,
            "source_id": f"prompt:{number}",
            "session_id": "s1",
            "role": "user",
            "body": body,
        },
    )


@pytest.fixture
def live(tmp_path):
    root = tmp_path / "live"
    root.mkdir()
    (root / "README.md").write_text("The storage schema migration is documented here.\n")
    engine = Engine(tmp_path / "live-registry")
    project = engine.register(root)["project_id"]
    for number in range(32):
        add_prompt(engine, project, number, f"{REAL} variant number {number}")
    add_prompt(engine, project, 100, models.EXTRACTION_CONTINUATION + "replayed stop reason text")
    add_prompt(engine, project, 101, " " + models.VERIFY_CONTINUATION + "replayed stop reason")
    add_prompt(engine, project, 102, models.LOOKUP_START + " injected pointer block for a prompt")
    add_prompt(engine, project, 103, "SECRET-QUARANTINED-PROMPT should never be measured at all")
    store = root / ".project-memory/memory.sqlite"
    with closing(sqlite3.connect(store)) as db, db:
        db.execute("UPDATE events SET quarantined=1 WHERE source_id='prompt:103'")
    return root, store


def snapshot(store):
    with closing(sqlite3.connect(store)) as db:
        # Logical content (schema and every row), not file bytes: an unrelated WAL checkpoint
        # may rewrite the file without changing anything the tool could have written.
        return hashlib.sha256("\n".join(db.iterdump()).encode()).hexdigest()


def test_measure_reads_only_a_copy_and_excludes_machine_and_quarantined_prompts(
    tool, live, tmp_path, capsys
):
    root, store = live
    before = snapshot(store)
    rows = tool.measure(root, store, 60, tmp_path / "scratch")
    assert len(rows) == 32
    assert all(row["skipped"] == "n" for row in rows)
    assert snapshot(store) == before  # the source store is unchanged: no schema or row writes
    assert not (root / ".project-memory/tuning").exists()
    assert (tmp_path / "scratch/project" / tool.STORE_RELATIVE).is_file()

    out = tool.write_csv(rows, tmp_path / "out")
    assert out.parent == tmp_path / "out"
    assert "SECRET-QUARANTINED" not in out.read_text()

    for line in tool.summarize(rows):
        print(line)
    printed = capsys.readouterr().out
    assert "storage schema" not in printed  # aggregates only, never prompt text
    assert "prompts=32 skipped=0" in printed


def test_tool_refuses_the_live_project_as_working_directory(tool, live):
    root, store = live
    with pytest.raises(SystemExit, match="BLOCKED"):
        tool.measure(root, store, 60, root)


def test_too_few_prompts_blocks_instead_of_inventing(tool, live, tmp_path):
    root, store = live
    with closing(sqlite3.connect(store)) as db, db:
        db.execute("DELETE FROM events WHERE source_id LIKE 'prompt:1%'")
    with pytest.raises(SystemExit, match="BLOCKED: only"):
        tool.measure(root, store, 60, tmp_path / "scratch")


def test_work_dir_inside_a_git_repository_is_refused_and_untouched(tool, live, tmp_path):
    root, store = live
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    with pytest.raises(SystemExit, match="BLOCKED"):
        tool.measure(root, store, 60, repo / "scratch")
    assert not (repo / "scratch").exists()


def test_work_dir_inside_the_project_root_is_refused(tool, live):
    root, store = live
    with pytest.raises(SystemExit, match="BLOCKED"):
        tool.measure(root, store, 60, root / "scratch")
    assert not (root / "scratch").exists()


def test_run_uses_a_throwaway_home_and_restores_the_environment(tool, live, tmp_path, monkeypatch):
    root, store = live
    real_home = tmp_path / "real-home"
    real_home.mkdir()
    monkeypatch.setenv("HOME", str(real_home))
    before = {name: os.environ.get(name) for name in tool.ISOLATED_ENV}
    tool.measure(root, store, 60, tmp_path / "scratch")
    assert list(real_home.iterdir()) == []
    assert {name: os.environ.get(name) for name in tool.ISOLATED_ENV} == before


def test_older_schema_copy_is_migrated_without_touching_the_source(tool, live, tmp_path):
    root, store = live
    with closing(sqlite3.connect(store)) as db, db:
        db.execute("DELETE FROM schema_migrations WHERE version=4")  # the store predates v4
        db.execute("ALTER TABLE events DROP COLUMN quarantined")
    before = snapshot(store)
    rows = tool.measure(root, store, 60, tmp_path / "scratch")
    assert (
        len(rows) == 33
    )  # 32 real plus the formerly quarantined one (its mark went with the column)
    assert snapshot(store) == before
    with closing(sqlite3.connect(store)) as db:
        assert "quarantined" not in [row[1] for row in db.execute("PRAGMA table_info(events)")]


def test_recommend_picks_the_best_f1_and_prefers_the_stricter_threshold(tool, capsys):
    rows = [{"skipped": "n", "best": "0.900", "expected": "y"} for _ in range(15)] + [
        {"skipped": "n", "best": "0.250", "expected": "n"} for _ in range(15)
    ]
    tool.recommend(rows)
    printed = capsys.readouterr().out
    assert "threshold=0.30 precision=1.00 recall=1.00 f1=1.00" in printed
    # 0.6 also scores f1=1.00; the tie goes to the stricter value.
    assert "recommend MIN_BEST_SCORE=0.6 (labelled=30, f1=1.00)" in printed
    with pytest.raises(SystemExit, match="BLOCKED"):
        tool.recommend(rows[:5])


def test_csv_directories_are_private(tool, tmp_path):
    out = tool.write_csv([], tmp_path / "a" / "b" / "c")
    for directory in (tmp_path / "a", tmp_path / "a" / "b", out.parent):
        assert oct(directory.stat().st_mode & 0o777) == "0o700"
