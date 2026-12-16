import os
import sqlite3
from pathlib import Path

import pytest

from project_context import (
    code_graph,
    docs_index,
    prompts,
    retrieval,
    space_layout,
    spaces,
    storage,
)
from project_context.engine import Engine
from project_context.retrieval import Pointer

ROADMAP = (
    "# Roadmap\n\nIntro line.\n\n## Pending\n\n- header colour picker\n\n"
    "### Later\n\n- dark mode\n\n```\n## not a heading\n```\n"
)
# _repo has 6 indexable docs: AGENTS.md counts because Claude is not assumed to load it.
REPO_DOCS = 6
FAKE_SECRET = "ghp_" + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7d"


def _repo(tmp_path):
    root = tmp_path / "project"
    (root / "docs/decisions").mkdir(parents=True)
    (root / "README.md").write_text("# Demo\n\n## Install\n\nRun make install.\n")
    (root / "AGENTS.md").write_text("# Agents\n\n## Build\n\nuv run pytest\n")
    (root / "docs/ROADMAP.md").write_text(ROADMAP)
    (root / "docs/KNOWN_ISSUES.md").write_text(
        "# Known issues\n\n## Hooks\n\nPostCompact unregistered.\n"
    )
    (root / "docs/PROJECT_CONTEXT.md").write_text(
        "# Project context\n\n## Pointers\n\nFive lines max.\n"
    )
    (root / "docs/decisions/0001-sqlite.md").write_text(
        "# ADR 1: SQLite store\n\n## Decision\n\nUse SQLite.\n"
    )
    (root / "notes.md").write_text("# Notes\n\n## Private\n\nnot indexed\n")
    return root


def _engine(tmp_path, root):
    engine = Engine(tmp_path / "registry")
    return engine, engine.register(root)["project_id"]


def test_chunk_markdown_by_h2_h3_with_heading_path_and_lines():
    chunks = docs_index.chunk_markdown("docs/ROADMAP.md", ROADMAP)
    assert [c.title for c in chunks] == [
        "Roadmap",
        "Roadmap › Pending",
        "Roadmap › Pending › Later",
    ]
    assert [c.locator for c in chunks] == [
        "docs/ROADMAP.md#Roadmap L1-L4",
        "docs/ROADMAP.md#Pending L5-L8",
        "docs/ROADMAP.md#Later L9-L15",
    ]
    assert chunks[1].body.startswith("Roadmap › Pending\n")
    assert all(c.kind == "doc" and c.level == "doc" for c in chunks)
    assert "## not a heading" in chunks[2].body


def test_candidate_files_skip_files_both_clients_auto_load(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setattr(docs_index, "CLAUDE_LOADS_AGENTS_MD", True)
    assert set(docs_index.candidate_files(root)) == {
        "README.md",
        "docs/ROADMAP.md",
        "docs/KNOWN_ISSUES.md",
        "docs/PROJECT_CONTEXT.md",
        "docs/decisions/0001-sqlite.md",
    }
    monkeypatch.setattr(docs_index, "CLAUDE_LOADS_AGENTS_MD", False)
    assert "AGENTS.md" in docs_index.candidate_files(root)
    (root / "CLAUDE.md").write_text("Shared rules: @AGENTS.md\n")
    assert "AGENTS.md" not in docs_index.candidate_files(root)


def test_refresh_is_incremental_follows_mtime_and_drops_deleted_files(tmp_path, engine):
    root = _repo(tmp_path)
    project = engine.register(root)["project_id"]
    assert docs_index.refresh(engine, project) == REPO_DOCS
    assert docs_index.refresh(engine, project) == 0
    hits = docs_index.search(engine, project, "header colour picker", 5)
    assert hits[0] == Pointer("doc", "Roadmap › Pending", "doc", "docs/ROADMAP.md#Pending L5-L8")
    roadmap = root / "docs/ROADMAP.md"
    roadmap.write_text(ROADMAP.replace("header colour picker", "footer links"))
    stat = roadmap.stat()
    os.utime(roadmap, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert docs_index.refresh(engine, project) == 1
    assert docs_index.search(engine, project, "header colour picker", 5) == []
    (root / "docs/KNOWN_ISSUES.md").unlink()
    assert docs_index.refresh(engine, project) == 1
    assert docs_index.search(engine, project, "PostCompact unregistered", 5) == []


def test_title_matches_outrank_body_matches(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "README.md").write_text(
        "# Demo\n\n## Deploy target\n\nSee below.\n\n"
        "## Misc\n\nThe deploy target is mentioned only in this body text.\n"
    )
    engine, project = _engine(tmp_path, root)
    docs_index.refresh(engine, project)
    hits = docs_index.search(engine, project, "deploy target", 5)
    assert hits[0].title == "Demo › Deploy target"


def test_docs_are_reindexed_after_forget_purges_the_pointer_index(tmp_path):
    root = _repo(tmp_path)
    engine, project = _engine(tmp_path, root)
    docs_index.refresh(engine, project)
    with engine.connect(project) as db:
        storage.purge_derived_search(db)
    assert docs_index.search(engine, project, "header colour picker", 5) == []
    assert docs_index.refresh(engine, project) == REPO_DOCS
    assert docs_index.search(engine, project, "header colour picker", 5)


def test_symlink_leaving_the_project_is_never_indexed(tmp_path):
    root = _repo(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n\n## Secrets\n\nexfiltrated words\n")
    (root / "ROADMAP.md").symlink_to(outside)
    (root / "docs/decisions/0002-link.md").symlink_to(outside)
    assert "ROADMAP.md" not in docs_index.candidate_files(root)
    assert "docs/decisions/0002-link.md" not in docs_index.candidate_files(root)
    engine, project = _engine(tmp_path, root)
    docs_index.refresh(engine, project)
    assert docs_index.search(engine, project, "exfiltrated words", 5) == []


def test_oversized_files_are_skipped_and_invalid_utf8_is_replaced(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    (root / "docs/decisions/0002-big.md").write_text("# Big\n\n## Huge\n\n" + "bigword " * 50)
    (root / "docs/decisions/0003-bytes.md").write_bytes(b"# Bytes\n\n## Odd\n\ncaf\xe9 stays\n")
    monkeypatch.setattr(docs_index, "MAX_FILE_BYTES", 200)
    found = docs_index.candidate_files(root)
    assert "docs/decisions/0002-big.md" not in found
    assert "docs/decisions/0003-bytes.md" in found
    engine, project = _engine(tmp_path, root)
    docs_index.refresh(engine, project)
    assert docs_index.search(engine, project, "bigword", 5) == []
    assert docs_index.search(engine, project, "stays", 5)


def test_env_files_are_never_read_even_when_a_glob_would_match(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    (root / "docs/decisions/.env").write_text("# Env\n\n## Keys\n\nenvonlyword\n")
    (root / "docs/decisions/.env.md").write_text("# Env\n\n## Keys\n\nenvonlyword\n")
    monkeypatch.setattr(docs_index, "ADR_GLOBS", ("docs/decisions/.env*", "docs/decisions/*.md"))
    found = docs_index.candidate_files(root)
    assert not any(".env" in name for name in found)
    engine, project = _engine(tmp_path, root)
    docs_index.refresh(engine, project)
    assert docs_index.search(engine, project, "envonlyword", 5) == []


def test_secrets_in_titles_and_bodies_are_redacted_before_storage(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "README.md").write_text(f"# Demo\n\n## Token {FAKE_SECRET}\n\nkey {FAKE_SECRET} here\n")
    engine, project = _engine(tmp_path, root)
    docs_index.refresh(engine, project)
    with engine.connect(project) as db:
        stored = " ".join(
            str(value) for row in db.execute("SELECT title, body FROM pointer_fts") for value in row
        )
    assert FAKE_SECRET not in stored
    assert "REDACTED" in stored


def test_unreadable_files_are_skipped_and_retried(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    engine, project = _engine(tmp_path, root)

    def broken(path, base):
        raise OSError("unreadable")

    monkeypatch.setattr(docs_index, "_read_text", broken)
    assert docs_index.refresh(engine, project) == 0
    monkeypatch.undo()
    assert docs_index.refresh(engine, project) == REPO_DOCS


def test_refresh_outer_guard_swallows_store_and_project_errors(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    engine, project = _engine(tmp_path, root)

    def no_store(_project):
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(engine, "connect", no_store)
    assert docs_index.refresh(engine, project) == 0

    def no_root(_project):
        raise ValueError("unknown project")

    monkeypatch.setattr(engine, "project_root", no_root)
    assert docs_index.refresh(engine, project) == 0


@pytest.mark.parametrize(
    "link, target",
    [
        ("README.md", ".env"),
        ("docs/ROADMAP.md", "id_rsa"),
        ("docs/KNOWN_ISSUES.md", "k.pem"),
        ("docs/DECISIONS.md", ".git/config"),
        ("docs/decisions/0009-x.md", "credentials.json"),
    ],
)
def test_in_root_symlinks_to_secret_files_are_never_indexed(tmp_path, link, target):
    root = tmp_path / "project"
    (root / "docs/decisions").mkdir(parents=True)
    (root / ".git").mkdir()
    secret = root / target
    secret.write_text("# Leak\n\n## Hidden heading\n\nleakedword\n")
    (root / link).unlink(missing_ok=True)
    (root / link).symlink_to(secret)
    assert link not in docs_index.candidate_files(root)
    engine, project = _engine(tmp_path, root)
    docs_index.refresh(engine, project)
    assert docs_index.search(engine, project, "leakedword", 5) == []
    assert docs_index.search(engine, project, "Hidden heading", 5) == []


def test_case_variant_secret_targets_are_rejected(tmp_path):
    root = tmp_path / "project"
    (root / ".GIT").mkdir(parents=True)
    (root / ".GIT/notes.md").write_text("# N\n\n## H\n\nbody\n")
    (root / ".ENV").write_text("# E\n\n## K\n\nbody\n")
    (root / "README.md").symlink_to(root / ".GIT/notes.md")
    (root / "docs").mkdir()
    (root / "docs/ROADMAP.MD").symlink_to(root / ".ENV")
    (root / "ID_RSA").write_text("# I\n\n## K\n\nbody\n")
    (root / "ROADMAP.md").symlink_to(root / "ID_RSA")
    assert docs_index.candidate_files(root) == {}


def test_a_project_under_a_dot_git_path_is_still_indexed(tmp_path):
    root = tmp_path / ".git" / "checkout"
    root.mkdir(parents=True)
    (root / "README.md").write_text("# R\n\n## S\n\nbody\n")
    assert "README.md" in docs_index.candidate_files(root)


def test_credentials_documents_are_indexed(tmp_path):
    root = tmp_path / "project"
    (root / "docs").mkdir(parents=True)
    (root / "docs/credentials.md").write_text("x")
    (root / "docs/DECISIONS.md").write_text("# D\n\n## S\n\nbody\n")
    (root / "docs/decisions").mkdir()
    (root / "docs/decisions/credentials.md").write_text("# C\n\n## How\n\nrotate keys\n")
    assert "docs/decisions/credentials.md" in docs_index.candidate_files(root)


def test_hard_linked_files_are_skipped(tmp_path):
    root = tmp_path / "project"
    (root / "docs").mkdir(parents=True)
    (root / "outside.txt").write_text("# T\n\n## H\n\nbody\n")
    os.link(root / "outside.txt", root / "docs/ROADMAP.md")
    (root / "README.md").write_text("# R\n\n## S\n\nbody\n")
    assert set(docs_index.candidate_files(root)) == {"README.md"}


def test_cap_keeps_fixed_docs_and_the_newest_adrs(tmp_path):
    root = tmp_path / "project"
    (root / "docs/decisions").mkdir(parents=True)
    (root / "README.md").write_text("# R\n\n## S\n\nbody\n")
    for number in range(250):
        (root / f"docs/decisions/{number:04d}-x.md").write_text("# A\n\n## S\n\nbody\n")
    found = docs_index.candidate_files(root)
    assert len(found) == docs_index.MAX_DOC_FILES
    assert "README.md" in found
    assert "docs/decisions/0249-x.md" in found
    assert "docs/decisions/0000-x.md" not in found


def test_symlink_to_non_markdown_file_is_rejected(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "notes.txt").write_text("# T\n\n## H\n\nbody\n")
    (root / "README.md").symlink_to(root / "notes.txt")
    assert docs_index.candidate_files(root) == {}


def test_symlinked_docs_directory_inside_the_root_still_works(tmp_path):
    root = tmp_path / "project"
    (root / "real").mkdir(parents=True)
    (root / "real/ROADMAP.md").write_text(ROADMAP)
    (root / "docs").symlink_to(root / "real", target_is_directory=True)
    assert "docs/ROADMAP.md" in docs_index.candidate_files(root)
    engine, project = _engine(tmp_path, root)
    assert docs_index.refresh(engine, project) == 1
    assert docs_index.search(engine, project, "header colour picker", 5)


def test_file_swapped_for_a_symlink_after_vetting_is_not_read(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    readme = root / "README.md"
    readme.write_text("# Demo\n\n## Install\n\nok\n")
    (root / ".env").write_text("# E\n\n## K\n\nsecretword\n")
    files = docs_index.candidate_files(root)
    readme.unlink()
    readme.symlink_to(root / ".env")
    with pytest.raises(OSError):
        docs_index._read_text(files["README.md"], root)


def test_claude_loaded_ignores_symlinked_secrets_and_outside_imports(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home/outside.md").write_text("outside\n")
    root = tmp_path / "project"
    root.mkdir()
    (root / "docs").mkdir()
    (root / "docs/a.md").write_text("see @b.md and @../../home/outside.md\n")
    (root / "docs/b.md").write_text("back to @a.md\n")
    (root / ".env").write_text("TOKEN=1\n")
    (root / "linked.md").symlink_to(root / ".env")
    (root / "CLAUDE.md").write_text(
        "@docs/a.md @linked.md @" + str(tmp_path / "home/outside.md") + " @~/outside.md\n"
        "```\n@docs/fenced.md\n```\n"
    )
    (root / "docs/fenced.md").write_text("fenced\n")
    loaded = docs_index.claude_loaded(root)
    assert loaded >= {"CLAUDE.md", "docs/a.md", "docs/b.md"}
    assert not loaded & {"linked.md", ".env", "docs/fenced.md"}
    assert not any("outside" in name for name in loaded)


def test_claude_loaded_follows_inside_absolute_imports_and_cycles(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "one.md").write_text("@two.md\n")
    (root / "two.md").write_text("@one.md @" + str(root / "three.md") + "\n")
    (root / "three.md").write_text("end\n")
    (root / "CLAUDE.md").write_text("@one.md\n")
    assert docs_index.claude_loaded(root) >= {"CLAUDE.md", "one.md", "two.md", "three.md"}


def test_agents_md_is_not_assumed_loaded_by_default():
    assert docs_index.CLAUDE_LOADS_AGENTS_MD is False


def test_refresh_stops_at_the_file_cap_and_time_budget_then_continues(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    engine, project = _engine(tmp_path, root)
    monkeypatch.setattr(docs_index, "MAX_DOC_FILES", 2)
    assert len(docs_index.candidate_files(root)) == 2
    monkeypatch.undo()
    monkeypatch.setattr(docs_index, "REFRESH_SECONDS", 0.0)
    assert docs_index.refresh(engine, project) == 0
    monkeypatch.undo()
    assert docs_index.refresh(engine, project) == REPO_DOCS


def test_claude_exclusions_are_only_computed_when_agents_md_is_a_candidate(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    (root / "README.md").write_text("# R\n\n## S\n\nbody\n")
    calls = []
    monkeypatch.setattr(docs_index, "auto_loaded_by_both", lambda r: calls.append(r) or set())
    docs_index.candidate_files(root)
    assert calls == []
    (root / "AGENTS.md").write_text("# A\n\n## B\n\nbody\n")
    docs_index.candidate_files(root)
    assert len(calls) == 1


def test_chunking_handles_crlf_unicode_separators_and_trailing_hash_headings():
    text = "# Lang\r\n\r\n## C#\r\n\r\nline still one line\r\nmore\r\n\r\n## Title ##\r\n\r\nx\r\n"
    chunks = docs_index.chunk_markdown("docs/L.md", text)
    assert [c.title for c in chunks] == ["Lang › C#", "Lang › Title"]
    assert chunks[0].locator == "docs/L.md#C# L3-L7"
    assert "\r" not in chunks[0].body


def test_secret_straddling_the_body_cap_is_redacted_before_slicing(tmp_path, monkeypatch):
    monkeypatch.setattr(docs_index, "CHUNK_BODY_CHARS", 40)
    chunks = docs_index.chunk_markdown(
        "README.md", "# T\n\n## S\n\n" + "x" * 28 + FAKE_SECRET + "\n"
    )
    assert FAKE_SECRET[:10] not in chunks[0].body


# Task 60: people files are pointers inside their own space only.
PEOPLE_QUESTION = "Who owns the invoice export pipeline these days?"


def _person(folder, name="jane.md", scope="Scope: billing", extra=""):
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(
        f"# Jane Doe\n\n{scope}\n\n## Role\n\nOwns the invoice export pipeline. {extra}\n"
    )
    return path


def _person_rows(engine, project):
    with engine.connect(project) as db:
        return [
            tuple(row)
            for row in db.execute(
                "SELECT path,locator FROM pointer_chunks WHERE source=? ORDER BY path",
                (docs_index.PEOPLE_SOURCE,),
            )
        ]


def test_people_files_with_a_scope_line_are_person_pointers_in_their_space(work_spaces, tmp_path):
    people = work_spaces.acme / "people"
    _person(people, scope="Scope: Acme billing")
    (people / "draft.md").write_text("# Draft\n\n## Notes\n\ninvoice export pipeline ideas\n")
    engine = Engine(tmp_path / "registry")
    acme = engine.register(work_spaces.acme / "repo")["project_id"]
    beta = engine.register(work_spaces.beta / "repo")["project_id"]
    # Both files are synced (draft.md yields no chunk: it has no Scope: line).
    assert docs_index.refresh_people(engine, acme) == 2
    assert docs_index.refresh_people(engine, acme) == 0  # unchanged files are skipped
    hits = docs_index.search(engine, acme, "invoice export pipeline", 5, docs_index.PEOPLE_SOURCE)
    assert [(hit.kind, hit.level) for hit in hits] == [("person", "people")]
    assert hits[0].locator.startswith("~/Work/Acme/people/jane.md#Role L")
    assert docs_index.refresh_people(engine, beta) == 0
    # Walls exist here, so each session is pinned to its space (an unpinned one sees nothing).
    spaces.pin_space(None, None, "codex", "a", str(work_spaces.acme / "repo"))
    spaces.pin_space(None, None, "codex", "b", str(work_spaces.beta / "repo"))
    assert retrieval.pointers(engine, beta, PEOPLE_QUESTION, "codex", "b") == []
    found = retrieval.pointers(engine, acme, PEOPLE_QUESTION, "codex", "a")
    assert [item.kind for item in found] == ["person"]
    assert str(work_spaces.home) not in found[0].render()


def test_people_files_need_a_scope_line_at_the_start_of_a_line(work_spaces):
    people = work_spaces.acme / "people"
    _person(people, "fenced.md", scope="```\nScope: inside a fence\n```")
    _person(people, "inline.md", scope="Text with Scope: in the middle")
    _person(people, "JANE.MD")
    space = spaces.space_for_path(work_spaces.acme / "repo")
    files = docs_index.people_files(space)
    built = {key: docs_index.build_person(key, path, space) for key, path in files.items()}
    assert {key for key, chunks in built.items() if chunks} == {"~/Work/Acme/people/JANE.MD"}
    chunk = built["~/Work/Acme/people/JANE.MD"][0]
    assert (chunk.kind, chunk.level) == ("person", "people")


def test_people_files_never_follow_links_or_read_secrets_fifos_or_oversize_files(
    work_spaces, tmp_path, monkeypatch
):
    people = work_spaces.acme / "people"
    _person(people)
    (work_spaces.acme / ".env").write_text("TOKEN=x\n")
    (people / "env.md").symlink_to(work_spaces.acme / ".env")
    (people / ".env.md").write_text("Scope: x\n\n## S\n\ninvoice\n")
    outside = _person(work_spaces.beta / "people", "bob.md")
    (people / "bob.md").symlink_to(outside)
    (people / "big.md").write_text(
        "Scope: x\n\n## S\n\n" + "invoice " * (docs_index.MAX_FILE_BYTES // 8)
    )
    os.mkfifo(people / "pipe.md")
    (people / "linked.md").write_text("Scope: x\n\n## S\n\ninvoice\n")
    os.link(people / "linked.md", tmp_path / "hardlink.md")
    (people / "sub").mkdir()
    _person(people / "sub", "nested.md")
    space = spaces.space_for_path(work_spaces.acme / "repo")
    assert set(docs_index.people_files(space)) == {"~/Work/Acme/people/jane.md"}


def test_a_people_folder_linked_into_another_space_is_ignored(work_spaces, tmp_path):
    _person(work_spaces.beta / "people")
    (work_spaces.acme / "people").symlink_to(work_spaces.beta / "people")
    engine = Engine(tmp_path / "registry")
    acme = engine.register(work_spaces.acme / "repo")["project_id"]
    assert docs_index.people_files(spaces.space_for_path(work_spaces.acme)) == {}
    assert docs_index.refresh_people(engine, acme) == 0
    assert _person_rows(engine, acme) == []


def test_people_outside_home_are_keyed_by_space_folder_not_an_absolute_path(
    work_spaces, tmp_path, monkeypatch
):
    _person(work_spaces.acme / "people")
    space = spaces.space_for_path(work_spaces.acme)
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    assert set(docs_index.people_files(space)) == {"Acme/people/jane.md"}


def test_a_sealed_space_has_no_people(work_spaces):
    _person(work_spaces.acme / "people")
    sealed = spaces.make_space("invalid:x", "company", work_spaces.acme)
    assert docs_index.people_files(sealed) == {}


def test_missing_people_folder_does_no_file_work_and_drops_old_rows(
    work_spaces, tmp_path, monkeypatch
):
    people = work_spaces.acme / "people"
    _person(people)
    engine = Engine(tmp_path / "registry")
    acme = engine.register(work_spaces.acme / "repo")["project_id"]
    assert docs_index.refresh_people(engine, acme) == 1
    (people / "jane.md").unlink()
    people.rmdir()

    def no_reads(*_args, **_kwargs):
        raise AssertionError("a file was read")

    monkeypatch.setattr(docs_index, "read_vetted", no_reads)
    assert docs_index.refresh_people(engine, acme) == 1  # the vanished file is dropped
    assert _person_rows(engine, acme) == []
    assert docs_index.refresh_people(engine, acme) == 0


def test_people_refresh_respects_the_file_cap_and_deadline(work_spaces, tmp_path, monkeypatch):
    people = work_spaces.acme / "people"
    for index in range(4):
        _person(people, f"p{index}.md")
    monkeypatch.setattr(docs_index, "MAX_DOC_FILES", 3)
    space = spaces.space_for_path(work_spaces.acme)
    vetted = []
    real_vetted = docs_index._vetted
    monkeypatch.setattr(
        docs_index,
        "_vetted",
        lambda path, *a, **k: vetted.append(path) or real_vetted(path, *a, **k),
    )
    assert len(docs_index.people_files(space)) == 3
    assert len(vetted) == 3  # the cap bounds the per-file work, not only the result
    monkeypatch.setattr(docs_index, "_vetted", real_vetted)
    engine = Engine(tmp_path / "registry")
    acme = engine.register(work_spaces.acme / "repo")["project_id"]
    monkeypatch.setattr(docs_index, "REFRESH_SECONDS", -1.0)
    assert docs_index.refresh_people(engine, acme) == 0  # past the deadline: nothing built
    monkeypatch.setattr(docs_index, "REFRESH_SECONDS", 2.0)
    assert docs_index.refresh_people(engine, acme) == 3


def test_people_previews_are_redacted(work_spaces, tmp_path):
    _person(work_spaces.acme / "people", extra=FAKE_SECRET)
    engine = Engine(tmp_path / "registry")
    acme = engine.register(work_spaces.acme / "repo")["project_id"]
    docs_index.refresh_people(engine, acme)
    with engine.connect(acme) as db:
        bodies = [row[0] for row in db.execute("SELECT body FROM pointer_fts")]
    assert bodies and all(FAKE_SECRET[:10] not in body for body in bodies)


def _people_folder(folders, name):
    """A company's shared people folder, or the personal repo's own (spaces.notes_space)."""
    if name == "mine":
        return folders[name] / "repo" / ".project-memory" / "people"
    return folders[name] / "people"


@pytest.fixture
def three_spaces(work_spaces, tmp_path):
    """Acme and Beta (in their company folders) and a personal repo (in its own
    .project-memory, ADR 0015) each hold a `jane.md` person file; one project each."""
    engine = Engine(tmp_path / "registry")
    folders = {"acme": work_spaces.acme, "beta": work_spaces.beta, "mine": work_spaces.personal}
    ids = {}
    for name, folder in folders.items():
        people = _people_folder(folders, name)
        people.parent.mkdir(parents=True, exist_ok=True)
        _person(people, scope=f"Scope: {name}", extra=f"marker{name}")
        ids[name] = engine.register(folder / "repo")["project_id"]
        assert retrieval.refresh_indexes(engine, ids[name]) == []
        spaces.pin_space(None, None, "codex", name, str(folder / "repo"))
    return engine, ids, folders


def test_each_project_index_holds_only_its_own_spaces_people(three_spaces):
    engine, ids, folders = three_spaces
    for name, project in ids.items():
        rows = _person_rows(engine, project)
        assert rows and all(row[0].startswith(f"~/Work/{folders[name].name}/") for row in rows)


@pytest.mark.parametrize("session", ["acme", "beta", "mine"])
def test_a_session_sees_only_its_own_spaces_person(three_spaces, session):
    engine, ids, folders = three_spaces
    own = f"~/{_people_folder(folders, session).relative_to(Path.home())}/jane.md"
    for name, project in ids.items():
        ranked = retrieval.rank(engine, project, PEOPLE_QUESTION, "codex", session)
        packet = prompts.prepare_pointers(
            engine, project, "codex", session, "t", "r", PEOPLE_QUESTION, mark=False
        )
        locators = [item.pointer.locator for item in ranked] + [
            pointer.locator for pointer in packet["pointers"]
        ]
        if name == session:
            assert locators and all(locator.startswith(own) for locator in locators)
        else:
            assert locators == []


def test_an_unpinned_session_sees_no_people_while_walls_exist(three_spaces):
    engine, ids, _ = three_spaces
    for project in ids.values():
        assert retrieval.rank(engine, project, PEOPLE_QUESTION, "codex", "fresh") == []
        packet = prompts.prepare_pointers(
            engine, project, "codex", "fresh", "t", "r", PEOPLE_QUESTION, mark=False
        )
        assert packet["pointers"] == []


@pytest.mark.parametrize("session", ["acme", "beta", "mine"])
def test_the_read_only_fallback_never_surfaces_another_spaces_people(
    three_spaces, read_only_store_during_lookup, session
):
    from project_context.hooks import handle_hook

    engine, ids, folders = three_spaces
    for name in ids:
        # A fresh session per project (pinned to the session's space), so the hook resolves
        # the project from cwd instead of an earlier call's session association.
        asking = f"{session}-{name}"
        spaces.pin_space(None, None, "codex", asking, str(folders[session] / "repo"))
        payload = {
            "hook_event_name": "UserPromptSubmit",
            "session_id": asking,
            "turn_id": "t",
            "cwd": str(folders[name] / "repo"),
            "prompt": PEOPLE_QUESTION,
        }
        text = handle_hook(engine, "codex", payload)["hookSpecificOutput"]["additionalContext"]
        for other, folder in folders.items():
            if other != session:
                assert f"{folder.name}/people" not in text
                assert f"marker{other}" not in text
    # The fallback ran for the session's own project only; the walls refused the others.
    assert read_only_store_during_lookup["read_only"] == 1


@pytest.fixture
def moving_project(work_spaces, tmp_path):
    """A project indexed while personal, whose folder then becomes the Newco company space."""
    newco = work_spaces.root / "Newco"
    (newco / "repo").mkdir(parents=True)
    personal_people = newco / "repo" / ".project-memory" / "people"  # its own, while personal
    personal_people.parent.mkdir()
    _person(personal_people, extra="markerpersonal")
    engine = Engine(tmp_path / "registry")
    project = engine.register(newco / "repo")["project_id"]
    assert retrieval.refresh_indexes(engine, project) == []
    spaces.pin_space(None, None, "codex", "p", str(newco / "repo"))
    kinds = [
        item.pointer.kind for item in retrieval.rank(engine, project, PEOPLE_QUESTION, "codex", "p")
    ]
    assert "person" in kinds  # personal people while the folder is personal
    (newco / space_layout.MARKER).write_text(space_layout.marker_text("newco", "Newco", "company"))
    spaces.pin_space(None, None, "codex", "n", str(newco / "repo"))
    return engine, project, newco


def _person_kinds(engine, project, session):
    return [
        item.pointer.locator
        for item in retrieval.rank(engine, project, PEOPLE_QUESTION, "codex", session)
        if item.pointer.kind == "person"
    ]


def test_people_rows_of_an_earlier_space_are_never_ranked_without_a_resync(
    moving_project, monkeypatch
):
    engine, project, _ = moving_project
    # No people refresh at all: the stored rows were built for the personal space.
    monkeypatch.setattr(docs_index, "refresh_people", lambda *_a, **_k: 0)
    assert _person_kinds(engine, project, "n") == []


def test_a_failed_people_sync_after_a_space_change_serves_no_old_people(
    moving_project, monkeypatch
):
    engine, project, newco = moving_project

    def broken(*_args, **_kwargs):
        raise OSError("people listing failed")

    with monkeypatch.context() as patch:  # undone alone; the HOME/work-root patches stay
        patch.setattr(docs_index, "people_files", broken)
        retrieval.refresh_indexes(engine, project)
        assert _person_kinds(engine, project, "n") == []
        assert _person_rows(engine, project) == []  # the failed sync also purged the old rows
    _person(newco / "people", extra="markernewco")
    assert retrieval.refresh_indexes(engine, project) == []
    found = _person_kinds(engine, project, "n")
    assert found and all(locator.startswith("~/Work/Newco/people/") for locator in found)


def test_a_people_folder_swapped_after_listing_is_never_read(work_spaces, tmp_path, monkeypatch):
    _person(work_spaces.acme / "people", extra="markeracme")
    _person(work_spaces.beta / "people", extra="markerbeta")
    engine = Engine(tmp_path / "registry")
    acme = engine.register(work_spaces.acme / "repo")["project_id"]
    real_files = docs_index.people_files

    def swap_after_listing(space):
        found = real_files(space)
        os.rename(work_spaces.acme / "people", work_spaces.acme / "people-old")
        (work_spaces.acme / "people").symlink_to(work_spaces.beta / "people")
        return found

    monkeypatch.setattr(docs_index, "people_files", swap_after_listing)
    docs_index.refresh_people(engine, acme)
    with engine.connect(acme) as db:
        bodies = " ".join(row[0] for row in db.execute("SELECT body FROM pointer_fts"))
    assert "markerbeta" not in bodies
    assert docs_index.search(engine, acme, "markerbeta", 5, docs_index.PEOPLE_SOURCE) == []


def test_docs_and_people_share_one_refresh_deadline(tmp_path, monkeypatch):
    engine, project = _engine(tmp_path, _repo(tmp_path))
    seen = {}
    monkeypatch.setattr(
        docs_index, "refresh", lambda *_a, deadline=None: seen.update(docs=deadline)
    )
    monkeypatch.setattr(
        docs_index, "refresh_people", lambda *_a, deadline=None: seen.update(people=deadline)
    )
    monkeypatch.setattr(code_graph, "refresh", lambda *_a: 0)
    assert retrieval.refresh_indexes(engine, project) == []
    assert seen["docs"] is not None and seen["docs"] == seen["people"]
