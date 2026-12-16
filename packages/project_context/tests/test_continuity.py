import fcntl
import hashlib
import importlib
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

import project_context
from project_context import (
    changelog_format,
    continuity,
    git_tools,
    knowledge,
    retrieval,
    session_log,
    verify_gate,
)
from project_context.engine import Engine
from project_context.ingest import keyed

S = "s"


def begin(engine, project, root, session=S, client="claude-code", turn="t1"):
    verify_gate.begin_turn(engine, project, client, session, turn, str(root))
    continuity.begin_turn(engine, project, client, session, str(root))


def state(engine, project, session=S, client="claude-code"):
    return continuity.turn_state(engine, project, client, session)


def digest(branch):
    return hashlib.sha1(branch.encode()).hexdigest()[:8]


def test_note_name_is_file_safe():
    assert continuity.note_name("feat/new thing") == f"feat-new-thing-{digest('feat/new thing')}"
    assert continuity.note_name("../../etc") == f"etc-{digest('../../etc')}"
    assert continuity.note_name("") == "no-git"


def test_note_name_keeps_clean_names_plain():
    for clean in ("main", "feat-x", "release-1.2", "no-git", "detached-abc1234"):
        assert continuity.note_name(clean) == clean


def test_note_name_distinguishes_branches_that_sanitise_alike():
    pairs = [
        ("feat/x", "feat-x"),
        ("Feat", "feat"),
        ("a" * 130 + "1", "a" * 130 + "2"),
        ("...", "...."),
    ]
    for first, second in pairs:
        assert continuity.note_name(first) != continuity.note_name(second)
        assert continuity.note_name(first).lower() != continuity.note_name(second).lower()
    assert len(continuity.note_name("a" * 130)) <= 129


@pytest.mark.parametrize(
    "branch", ["../../x", "..", ".", "a/../../b", "/abs/path", "feat/ünï code", "x\0y", "a b\tc"]
)
def test_resume_path_never_escapes_the_resume_folder(tmp_path, branch):
    path = continuity.resume_path(tmp_path, branch)
    folder = (tmp_path / ".project-memory" / "resume").resolve()
    assert path.parent == tmp_path / ".project-memory" / "resume"
    assert path.resolve().parent == folder
    assert path.name.endswith(".md") and "/" not in path.name


def test_resume_path_is_under_project_memory(tmp_path):
    expected = tmp_path / ".project-memory" / "resume" / "main.md"
    assert continuity.resume_path(tmp_path, "main") == expected
    hashed = f"feat-x-{digest('feat/x')}.md"
    assert continuity.resume_path(tmp_path, "feat/x").name == hashed


def test_split_note_and_section():
    text = (
        continuity.HEADER_MARK
        + "\n"
        + (
            "Branch: main · HEAD: abc1234 · Updated: 2026-12-09T10:00:00.000000Z · "
            "Client: codex · Session: s1\n\n## Goal\nship it\n\n## Done\n- a\n- b\n"
        )
    )
    header, body = continuity.split_note(text)
    assert header == {
        "branch": "main",
        "head": "abc1234",
        "updated": "2026-12-09T10:00:00.000000Z",
        "client": "codex",
        "session": "s1",
    }
    assert continuity.section(body, "Goal") == "ship it"
    assert continuity.section(body, "Done") == "- a\n- b"
    assert continuity.section(body, "Next step") == ""
    assert continuity.split_note("## Goal\nx\n") == (None, "## Goal\nx\n")


def test_template_has_every_heading_and_no_content():
    text = continuity.template()
    assert [line[3:] for line in text.splitlines() if line.startswith("## ")] == list(
        continuity.HEADINGS
    )
    assert all(continuity.section(text, heading) == "" for heading in continuity.HEADINGS)


def test_write_resume_fixture_matches_the_format(git_project, write_resume):
    _, root, _ = git_project
    path = write_resume(root, goal="g")
    assert path == continuity.resume_path(root, "main")
    assert continuity.section(path.read_text(), "Goal") == "g"
    assert continuity.section(path.read_text(), "Next step") == "run the suite"


def test_begin_turn_creates_the_template_and_a_snapshot(git_project):
    engine, root, project = git_project
    begin(engine, project, root)
    path = continuity.resume_path(root, "main")
    assert path.read_text() == continuity.template()
    snap = state(engine, project)
    assert snap["root"] == str(root) and snap["branch"] == "main"
    assert snap["path"] == str(path) and snap["blocks"] == 0 and snap["updated"] is False


def test_begin_turn_keeps_an_existing_note(git_project, write_resume):
    engine, root, project = git_project
    path = write_resume(root)
    before = path.read_text()
    begin(engine, project, root)
    assert path.read_text() == before
    assert state(engine, project)["note_hash"] is not None


def test_session_start_time_is_kept_across_turns(git_project):
    engine, root, project = git_project
    begin(engine, project, root, turn="t1")
    first = state(engine, project)["started"]
    begin(engine, project, root, turn="t2")
    assert state(engine, project)["started"] == first


def test_secret_bearing_session_id_is_keyed_not_stored(git_project):
    engine, root, project = git_project
    session = "sk-" + "a1b2c3d4" * 6
    continuity.begin_turn(engine, project, "claude-code", session, str(root))
    with engine.connect(project) as db:
        keys = [r[0] for r in db.execute("SELECT source_id FROM sync_state")]
    assert not any(session in key for key in keys)
    assert state(engine, project, session=session) is not None


def test_detached_head_note_is_keyed_by_sha(git_project, git):
    engine, root, project = git_project
    git(root, "checkout", "-q", "--detach")
    sha = git_tools.head_sha(root, short=True)
    begin(engine, project, root)
    assert state(engine, project)["branch"] == f"detached-{sha}"
    assert continuity.resume_path(root, f"detached-{sha}").is_file()


def test_no_git_keeps_a_snapshot_but_writes_no_note(tmp_path, engine):
    plain = tmp_path / "plain"
    plain.mkdir()
    project = engine.register(plain)["project_id"]
    continuity.begin_turn(engine, project, "codex", S, str(plain))
    snap = continuity.turn_state(engine, project, "codex", S)
    assert snap["root"] is None and snap["branch"] == "no-git"
    assert not (plain / ".project-memory" / "resume").exists()


def test_split_note_and_section_tolerate_crlf_bom_and_blank_lines():
    text = (
        "﻿\r\n"
        + continuity.HEADER_MARK
        + "\r\nBranch: main · HEAD: abc · Updated: u · Client: codex · Session: s1\r\n\r\n"
        "## Goal\r\nship it\r\n\r\n## Done\r\n- a\r\n"
    )
    header, body = continuity.split_note(text)
    assert header is not None and header["branch"] == "main" and header["session"] == "s1"
    assert continuity.section(body, "Goal") == "ship it"
    assert continuity.section(body, "Done") == "- a"
    assert continuity.section("## Goal\r\nx\r\n## Done\r\ny\r\n", "Goal") == "x"


def test_section_ignores_headings_inside_fenced_code():
    text = "## Goal\nrun:\n```\n## not a heading\nls\n```\nafter\n\n## Done\n- a\n"
    assert continuity.section(text, "Goal") == "run:\n```\n## not a heading\nls\n```\nafter"
    assert continuity.section(text, "Done") == "- a"
    assert continuity.section("```\n## Goal\nx\n```\n", "Goal") == ""


def test_begin_turn_never_raises_on_the_hook_path(git_project, monkeypatch):
    engine, root, project = git_project

    def broken(project_id):
        raise ValueError("root moved")

    monkeypatch.setattr(engine, "project_root", broken)
    continuity.begin_turn(engine, project, "claude-code", S, str(root))


def test_begin_turn_reports_a_swallowed_failure_on_stderr(git_project, monkeypatch, capsys):
    engine, root, project = git_project

    def broken(project_id):
        raise ValueError("root moved")

    monkeypatch.setattr(engine, "project_root", broken)
    continuity.begin_turn(engine, project, "claude-code", S, str(root))
    err = capsys.readouterr().err
    assert "ValueError" in err and "root moved" in err and err.count("\n") == 1


def test_create_note_leaves_no_temp_file_and_keeps_a_filled_note(tmp_path):
    path = continuity.resume_path(tmp_path, "main")
    assert continuity.create_note(path, tmp_path) is True
    assert [p.name for p in path.parent.iterdir()] == ["main.md"]
    path.write_text("filled")
    assert continuity.create_note(path, tmp_path) is False
    assert [p.name for p in path.parent.iterdir()] == ["main.md"]
    assert path.read_text() == "filled"


def test_create_note_is_never_visible_half_written(tmp_path, monkeypatch):
    path = continuity.resume_path(tmp_path, "main")
    seen = []
    real_link = continuity.os.link

    def spy(src, dst, *args, **kwargs):
        seen.append(Path(src).read_text())  # the temp file is complete before it is linked
        return real_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(continuity.os, "link", spy)
    assert continuity.create_note(path, tmp_path) is True
    assert seen == [continuity.template()]


def test_create_note_never_overwrites_a_filled_note(tmp_path):
    path = continuity.resume_path(tmp_path, "main")
    assert continuity.create_note(path, tmp_path) is True
    path.write_text("## Goal\nfilled by session one\n")
    assert continuity.create_note(path, tmp_path) is False
    assert path.read_text() == "## Goal\nfilled by session one\n"


def test_create_note_refuses_a_dangling_symlink(tmp_path):
    path = continuity.resume_path(tmp_path, "main")
    path.parent.mkdir(parents=True)
    target = tmp_path / "elsewhere.md"
    path.symlink_to(target)
    assert continuity.create_note(path, tmp_path) is False
    assert not target.exists()


def test_create_note_refuses_a_resume_folder_pointing_outside(tmp_path):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    (root / ".project-memory").mkdir(parents=True)
    outside.mkdir()
    (root / ".project-memory" / "resume").symlink_to(outside, target_is_directory=True)
    assert continuity.create_note(continuity.resume_path(root, "main"), root) is False
    assert list(outside.iterdir()) == []


def test_begin_turn_with_an_unsafe_note_folder_keeps_no_path(git_project, tmp_path):
    engine, root, project = git_project
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / ".project-memory").mkdir(exist_ok=True)
    (root / ".project-memory" / "resume").symlink_to(outside, target_is_directory=True)
    begin(engine, project, root)
    assert state(engine, project)["path"] is None
    assert list(outside.iterdir()) == []


def test_cwd_in_another_repository_uses_the_project_branch(git_project, git, tmp_path):
    engine, root, project = git_project
    git(root, "checkout", "-q", "-b", "feat/y")
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    (other / "f").write_text("x")
    git(other, "add", ".")
    git(other, "commit", "-qm", "i")
    begin(engine, project, other)
    assert state(engine, project)["branch"] == "feat/y"
    assert not continuity.resume_path(root, "main").exists()
    assert continuity.resume_path(root, "feat/y").is_file()


def test_linked_worktree_uses_its_own_branch_in_the_project_notes(git_project, git, tmp_path):
    engine, root, project = git_project
    wt = tmp_path / "wt"
    git(root, "worktree", "add", "-q", "-b", "wt-branch", str(wt))
    begin(engine, project, wt)
    assert state(engine, project)["branch"] == "wt-branch"
    # The worktree holds the session's copy; the main note appears when it is first saved.
    assert continuity.resume_path(wt, "wt-branch").is_file()
    assert state(engine, project)["main_path"] == str(continuity.resume_path(root, "wt-branch"))


def _worktree(git, root, tmp_path, branch="wt-branch"):
    wt = (tmp_path / "wt").resolve()
    git(root, "worktree", "add", "-q", "-b", branch, str(wt))
    return wt


def test_worktree_session_keeps_its_note_in_the_worktree_seeded_from_main(
    git_project, git, tmp_path, write_resume
):
    engine, root, project = git_project
    wt = _worktree(git, root, tmp_path)
    write_resume(root, goal="earlier plan", branch="wt-branch")  # an earlier session's note
    begin(engine, project, wt)
    note = continuity.resume_path(wt, "wt-branch")
    assert state(engine, project)["path"] == str(note)
    assert "earlier plan" in note.read_text()  # the worktree copy starts from the main note


def test_worktree_note_saves_and_copies_back_to_the_main_checkout(
    git_project, git, tmp_path, write_resume
):
    engine, root, project = git_project
    wt = _worktree(git, root, tmp_path)
    begin(engine, project, wt)
    write_resume(wt, goal="worktree plan", branch="wt-branch")
    assert save(engine, project) == (True, None)
    main = continuity.resume_path(root, "wt-branch")
    assert main.read_text() == continuity.resume_path(wt, "wt-branch").read_text()
    header, body = continuity.split_note(main.read_text())
    assert header["branch"] == "wt-branch" and "worktree plan" in body


def test_worktree_stop_check_asks_for_the_worktree_note(git_project, git, tmp_path, write_resume):
    engine, root, project = git_project
    wt = _worktree(git, root, tmp_path)
    begin(engine, project, wt)
    (wt / "src" / "a.py").write_text("x = 2\n")
    verdict = stop(engine, project)
    assert str(continuity.resume_path(wt, "wt-branch")) in verdict["reason"]
    assert str(root) + "/.project-memory" not in verdict["reason"]
    write_resume(wt, goal="done in worktree", branch="wt-branch")
    assert stop(engine, project).get("decision") != "block"
    assert "done in worktree" in continuity.resume_path(root, "wt-branch").read_text()


def test_worktree_note_stays_out_of_git_even_without_an_ignore_line(git_project, git, tmp_path):
    engine, root, project = git_project
    wt = _worktree(git, root, tmp_path)
    (wt / ".gitignore").write_text("")  # this branch's .gitignore lacks the memory folder
    git(wt, "commit", "-qam", "drop ignore")
    begin(engine, project, wt)
    assert continuity.resume_path(wt, "wt-branch").is_file()
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=wt, capture_output=True, text=True, check=True
    )
    assert ".project-memory" not in status.stdout
    assert (wt / ".gitignore").read_text() == ""  # tracked files are never edited


def test_main_checkout_session_keeps_the_note_at_the_project_root(git_project):
    engine, root, project = git_project
    begin(engine, project, root)
    assert state(engine, project)["path"] == str(continuity.resume_path(root, "main"))


def test_project_nested_in_a_larger_repository_uses_its_own_branch(tmp_path, engine, git):
    big = (tmp_path / "big").resolve()
    (big / "sub").mkdir(parents=True)
    (big / "sub" / "f").write_text("x")
    git(big, "init", "-q", "-b", "trunk")
    git(big, "add", ".")
    git(big, "commit", "-qm", "i")
    project = engine.register(big / "sub")["project_id"]
    # register() resolves a subdirectory to the repository's main checkout, so notes live there.
    assert engine.project_root(project) == big
    continuity.begin_turn(engine, project, "codex", S, str(big / "sub"))
    assert continuity.turn_state(engine, project, "codex", S)["branch"] == "trunk"
    assert continuity.resume_path(big, "trunk").is_file()
    assert not (big / "sub" / ".project-memory").exists()


def test_clearing_the_turn_does_not_reset_the_session_start(git_project):
    engine, root, project = git_project
    begin(engine, project, root)
    first = state(engine, project)["started"]
    continuity.clear_turn(engine, project, "claude-code", S)
    begin(engine, project, root, turn="t2")
    assert state(engine, project)["started"] == first


def test_clear_turn_removes_the_snapshot(git_project):
    engine, root, project = git_project
    begin(engine, project, root)
    continuity.clear_turn(engine, project, "claude-code", S)
    assert state(engine, project) is None


def save(engine, project, session=S, client="claude-code"):
    snap = continuity.turn_state(engine, project, client, session)
    return continuity.save_note(engine, project, client, session, snap)


def short_head(root):
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_hook_writes_the_header_and_keeps_the_body(git_project, write_resume):
    engine, root, project = git_project
    begin(engine, project, root)
    write_resume(root, goal="ship the card")
    assert save(engine, project) == (True, None)
    header, body = continuity.split_note(continuity.resume_path(root, "main").read_text())
    assert header["branch"] == "main" and header["head"] == short_head(root)
    assert header["client"] == "claude-code" and header["session"] == S
    assert continuity.section(body, "Goal") == "ship the card"


def test_unchanged_note_is_not_an_update(git_project):
    engine, root, project = git_project
    begin(engine, project, root)
    assert save(engine, project) == (False, None)


def test_history_keeps_the_last_five_versions(git_project, write_resume):
    engine, root, project = git_project
    for index in range(7):
        begin(engine, project, root, turn=f"t{index}")
        write_resume(root, goal=f"goal {index}")
        assert save(engine, project)[0] is True
    folder = continuity.resume_path(root, "main").parent / ".history" / "main"
    versions = sorted(folder.glob("*.md"))
    assert len(versions) == continuity.HISTORY_KEEP == 5
    assert "goal 2" in versions[0].read_text() and "goal 6" in versions[-1].read_text()


def test_an_older_session_cannot_overwrite_a_newer_sessions_note(git_project, write_resume):
    engine, root, project = git_project
    begin(engine, project, root, session="old")
    begin(engine, project, root, session="new")
    write_resume(root, goal="new plan")
    assert save(engine, project, session="new") == (True, None)
    write_resume(root, goal="old plan")
    updated, notice = save(engine, project, session="old")
    assert updated is True and "newer session (new)" in notice
    path = continuity.resume_path(root, "main")
    header, body = continuity.split_note(path.read_text())
    assert header["session"] == "new" and continuity.section(body, "Goal") == "new plan"
    asides = sorted(path.parent.glob("main.conflict-old-*.md"))
    assert len(asides) == 1 and "old plan" in asides[0].read_text(encoding="utf-8")


def test_a_later_session_may_replace_an_older_note(git_project, write_resume):
    engine, root, project = git_project
    begin(engine, project, root, session="first")
    write_resume(root, goal="first plan")
    save(engine, project, session="first")
    begin(engine, project, root, session="second")
    write_resume(root, goal="second plan")
    assert save(engine, project, session="second") == (True, None)
    header, _ = continuity.split_note(continuity.resume_path(root, "main").read_text())
    assert header["session"] == "second"


def test_note_is_mirrored_into_the_store(git_project, write_resume):
    engine, root, project = git_project
    begin(engine, project, root)
    write_resume(root, goal="mirror me")
    save(engine, project)
    with engine.connect(project) as db:
        row = db.execute("SELECT body,branch FROM events WHERE source='resume-note'").fetchone()
    assert "mirror me" in row["body"] and row["branch"] == "main"


def test_mirror_failure_is_a_notice_not_an_error(git_project, write_resume, monkeypatch):
    engine, root, project = git_project
    begin(engine, project, root)
    write_resume(root, goal="kept locally")

    def broken(*_args, **_kwargs):
        raise OSError("store")

    monkeypatch.setattr(engine, "record_event", broken)
    updated, notice = save(engine, project)
    assert updated is True and "not mirrored" in notice
    assert "kept locally" in continuity.resume_path(root, "main").read_text()


def test_a_secret_in_the_note_never_reaches_the_store_raw(git_project, write_resume):
    engine, root, project = git_project
    begin(engine, project, root)
    secret = "sk-" + "Zq9xW3" * 8
    write_resume(root, goal=f"deploy with {secret}")
    assert save(engine, project)[0] is True
    with engine.connect(project) as db:
        dump = " ".join(
            str(value)
            for table in ("events", "sync_state")
            for row in db.execute(f"SELECT * FROM {table}")
            for value in tuple(row)
        )
    assert secret not in dump
    assert "resume-note" in dump


def test_mirror_keys_the_session_id_like_other_events(git_project, write_resume):
    engine, root, project = git_project
    session = "sk-" + "a1b2c3d4" * 6
    begin(engine, project, root, session=session)
    write_resume(root, goal="keyed")
    assert save(engine, project, session=session)[0] is True
    with engine.connect(project) as db:
        row = db.execute("SELECT session_id FROM events WHERE source='resume-note'").fetchone()
    assert row["session_id"] != session


def test_an_unsafe_note_path_is_never_written(git_project):
    engine, root, project = git_project
    begin(engine, project, root)
    snap = state(engine, project)
    snap["path"] = None
    assert continuity.save_note(engine, project, "claude-code", S, snap) == (False, None)


def test_a_note_replaced_by_a_symlink_is_not_followed(git_project, tmp_path):
    engine, root, project = git_project
    begin(engine, project, root)
    path = continuity.resume_path(root, "main")
    outside = tmp_path / "outside.md"
    outside.write_text("## Goal\nescaped\n")
    path.unlink()
    path.symlink_to(outside)
    assert save(engine, project) == (False, None)
    assert outside.read_text() == "## Goal\nescaped\n"


def test_git_failure_still_saves_with_a_blank_head(git_project, write_resume, monkeypatch):
    engine, root, project = git_project
    begin(engine, project, root)
    write_resume(root, goal="no head")
    monkeypatch.setattr(git_tools, "head_sha", lambda *_a, **_k: None)
    assert save(engine, project) == (True, None)
    header, _ = continuity.split_note(continuity.resume_path(root, "main").read_text())
    assert header["head"] == "-"


def _conflict(engine, project, root, write_resume, old="old", new="new"):
    begin(engine, project, root, session=old)
    begin(engine, project, root, session=new)
    write_resume(root, goal="new plan")
    save(engine, project, session=new)


def test_two_conflicts_from_one_session_keep_both_asides(git_project, write_resume):
    engine, root, project = git_project
    _conflict(engine, project, root, write_resume)
    for goal in ("first stale", "second stale"):
        write_resume(root, goal=goal)
        assert "newer session" in save(engine, project, session="old")[1]
    asides = sorted(continuity.resume_path(root, "main").parent.glob("main.conflict-*.md"))
    texts = [a.read_text(encoding="utf-8") for a in asides]
    assert len(asides) == 2
    assert any("first stale" in t for t in texts) and any("second stale" in t for t in texts)


def test_conflict_aside_is_mirrored_into_the_store(git_project, write_resume):
    engine, root, project = git_project
    _conflict(engine, project, root, write_resume)
    write_resume(root, goal="stale words")
    save(engine, project, session="old")
    with engine.connect(project) as db:
        bodies = [
            r["body"] for r in db.execute("SELECT body FROM events WHERE source='resume-note'")
        ]
    assert any("stale words" in b for b in bodies)


@pytest.mark.parametrize("kind", ["directory", "symlink"])
def test_a_failed_aside_write_leaves_the_note_and_says_so(
    git_project, write_resume, monkeypatch, tmp_path, kind
):
    engine, root, project = git_project
    _conflict(engine, project, root, write_resume)
    monkeypatch.setattr(continuity.time, "time_ns", lambda: 5)
    path = continuity.resume_path(root, "main")
    aside = path.with_name(f"main.conflict-old-{5:020d}.md")
    if kind == "directory":
        aside.mkdir()
    else:
        aside.symlink_to(tmp_path / "elsewhere")
    write_resume(root, goal="stale words")
    updated, notice = save(engine, project, session="old")
    assert updated is False and "could not be set aside" in notice
    assert "stale words" in path.read_text(encoding="utf-8")


def test_a_newer_header_blocks_a_stale_save_without_history(git_project, write_resume):
    engine, root, project = git_project
    _conflict(engine, project, root, write_resume)
    path = continuity.resume_path(root, "main")
    live = path.read_text(encoding="utf-8")
    for old in (path.parent / ".history").rglob("*.md"):
        old.unlink()
    write_resume(root, goal="stale")
    path.write_text(live.replace("new plan", "stale"), encoding="utf-8")
    _updated, notice = save(engine, project, session="old")
    header, _ = continuity.split_note(path.read_text(encoding="utf-8"))
    assert header["session"] == "new" and "newer session" in notice
    assert list(path.parent.glob("main.conflict-old-*.md"))


def test_a_held_lock_means_no_write(git_project, write_resume, monkeypatch):
    engine, root, project = git_project
    begin(engine, project, root)
    write_resume(root, goal="locked out")
    monkeypatch.setattr(continuity, "_LOCK_WAIT", 0.1)
    path = continuity.resume_path(root, "main")
    fd = os.open(path.parent / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        updated, notice = save(engine, project)
    finally:
        os.close(fd)
    assert updated is False and "another session" in notice
    assert continuity.split_note(path.read_text(encoding="utf-8"))[0] is None
    assert not (path.parent / ".history").exists()


def test_a_symlinked_lock_file_is_refused(git_project, write_resume, tmp_path):
    engine, root, project = git_project
    begin(engine, project, root)
    write_resume(root, goal="x")
    path = continuity.resume_path(root, "main")
    (path.parent / ".lock").symlink_to(tmp_path / "target")
    assert save(engine, project)[0] is False
    assert not (tmp_path / "target").exists()


def test_history_failure_never_raises_after_the_note_is_written(git_project, write_resume):
    engine, root, project = git_project
    begin(engine, project, root)
    write_resume(root, goal="durable")
    path = continuity.resume_path(root, "main")
    folder = path.parent / ".history" / "main"
    folder.mkdir(parents=True)
    (folder / f"{1:020d}-a.md").mkdir()
    (folder / f"{1:020d}-a.md" / "keep").write_text("x")
    for number in range(2, 7):
        (folder / f"{number:020d}-a.md").write_text(f"## Goal\ndummy {number}\n")
    updated, _ = save(engine, project)
    assert updated is True
    assert "durable" in path.read_text(encoding="utf-8")


def test_secret_looking_session_is_keyed_everywhere(git_project, write_resume):
    engine, root, project = git_project
    session = "sk-" + "a1b2c3d4" * 6
    begin(engine, project, root, session=session)
    write_resume(root, goal="keyed")
    assert save(engine, project, session=session)[0] is True
    folder = continuity.resume_path(root, "main").parent
    header, _ = continuity.split_note((folder / "main.md").read_text(encoding="utf-8"))
    assert header["session"] == keyed(session)
    names = " ".join(str(p.relative_to(folder)) for p in folder.rglob("*"))
    assert session not in names and session not in (folder / "main.md").read_text(encoding="utf-8")


def test_history_names_keep_a_distinct_tag_for_long_session_ids(git_project, write_resume):
    engine, root, project = git_project
    sessions = ["long-session-id-" + "x" * 30 + suffix for suffix in ("A", "B")]
    for session in sessions:
        begin(engine, project, root, session=session)
        write_resume(root, goal=f"g {session}")
        save(engine, project, session=session)
    folder = continuity.resume_path(root, "main").parent / ".history" / "main"
    tags = {p.name.split("-", 1)[1] for p in folder.glob("*.md")}
    assert len(tags) == 2


def test_a_failed_main_write_returns_a_notice(git_project, write_resume, monkeypatch):
    engine, root, project = git_project
    begin(engine, project, root)
    write_resume(root, goal="x")
    monkeypatch.setattr(continuity, "write_safely", lambda *_a, **_k: False)
    updated, notice = save(engine, project)
    assert updated is False and "could not be saved" in notice


def test_replace_keeps_the_file_mode(tmp_path):
    target = tmp_path / "n.md"
    target.write_text("a")
    target.chmod(0o640)
    assert continuity.write_safely(target, tmp_path, "b", replace=True)
    assert target.read_text() == "b" and target.stat().st_mode & 0o777 == 0o640


def test_write_safely_never_overwrites_without_replace(tmp_path):
    target = tmp_path / "n.md"
    target.write_text("keep")
    assert continuity.write_safely(target, tmp_path, "new", replace=False) is False
    assert target.read_text() == "keep"
    assert [p.name for p in tmp_path.iterdir()] == ["n.md"]


def test_write_safely_refuses_a_path_outside_the_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "out.md"
    assert continuity.write_safely(outside, root, "x", replace=True) is False
    assert not outside.exists()


def test_write_safely_leaves_no_temp_file_after_a_failure(tmp_path):
    target = tmp_path / "dir.md"
    target.mkdir()
    assert continuity.write_safely(target, tmp_path, "x", replace=True) is False
    assert continuity.write_safely(tmp_path / "bad.md", tmp_path, "\ud800", replace=True) is False
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dir.md"]


def test_a_stale_in_place_body_edit_is_restored_to_the_owners_text(git_project, write_resume):
    engine, root, project = git_project
    _conflict(engine, project, root, write_resume)
    path = continuity.resume_path(root, "main")
    live = path.read_text(encoding="utf-8")
    header_text, _ = live.split("## Goal", 1)
    path.write_text(header_text + "## Goal\nstale in place\n", encoding="utf-8")
    updated, notice = save(engine, project, session="old")
    assert updated is True and "newer session (new)" in notice
    header, body = continuity.split_note(path.read_text(encoding="utf-8"))
    assert header["session"] == "new" and continuity.section(body, "Goal") == "new plan"
    asides = list(path.parent.glob("main.conflict-old-*.md"))
    assert len(asides) == 1 and "stale in place" in asides[0].read_text(encoding="utf-8")


def _fail_note_replace(monkeypatch):
    real = continuity.write_safely

    def write(path, root, text, replace):
        if path.name == "main.md" and replace:
            return False
        return real(path, root, text, replace)

    monkeypatch.setattr(continuity, "write_safely", write)
    return real


def test_a_failed_note_write_creates_no_history_and_a_retry_stamps_it(
    git_project, write_resume, monkeypatch
):
    engine, root, project = git_project
    begin(engine, project, root)
    write_resume(root, goal="retry me")
    snap = state(engine, project)
    real = _fail_note_replace(monkeypatch)
    assert continuity.save_note(engine, project, "claude-code", S, snap)[0] is False
    path = continuity.resume_path(root, "main")
    assert not (path.parent / ".history").exists()
    monkeypatch.setattr(continuity, "write_safely", real)
    assert continuity.save_note(engine, project, "claude-code", S, snap)[0] is True
    assert continuity.split_note(path.read_text(encoding="utf-8"))[0] is not None
    assert len(list((path.parent / ".history" / "main").glob("*.md"))) == 1


def test_a_failed_restore_still_updates_the_hash_so_no_second_aside(
    git_project, write_resume, monkeypatch
):
    engine, root, project = git_project
    _conflict(engine, project, root, write_resume)
    write_resume(root, goal="stale")
    snap = state(engine, project, session="old")
    _fail_note_replace(monkeypatch)
    updated, notice = continuity.save_note(engine, project, "claude-code", "old", snap)
    assert updated is False and "could not be restored" in notice
    again = continuity.save_note(engine, project, "claude-code", "old", snap)
    assert again == (False, None)
    path = continuity.resume_path(root, "main")
    assert len(list(path.parent.glob("main.conflict-old-*.md"))) == 1


def test_no_snapshot_is_a_quiet_no_op(git_project):
    engine, _, project = git_project
    assert continuity.save_note(engine, project, "claude-code", S, None) == (False, None)


def stop(engine, project, session=S, client="claude-code"):
    return continuity.check_stop(engine, project, client, session, {"last_assistant_message": "ok"})


def edit(root):
    (root / "src" / "a.py").write_text("x = 2\n")


def passing_check(engine, project, root):
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    edit(root)


def verified(engine, project):
    out = verify_gate.check_stop(engine, project, "claude-code", S, {})
    assert out["systemMessage"].startswith("Verified")


def add_changelog(root, line):
    with (root / "CHANGELOG.md").open("a") as handle:
        handle.write(line + "\n")


def test_source_change_without_note_blocks_once_then_warns(git_project):
    engine, root, project = git_project
    begin(engine, project, root)
    edit(root)
    first = stop(engine, project)
    assert first["decision"] == "block"
    assert first["reason"].startswith(continuity.RECORD_CONTINUATION)
    assert "resume note" in first["reason"] and "Next step" in first["reason"]
    assert "CHANGELOG" not in first["reason"]
    second = stop(engine, project)
    assert "decision" not in second
    assert "Record check: finished without a resume-note update" in second["systemMessage"]


def test_docs_only_turn_is_not_blocked(git_project):
    engine, root, project = git_project
    begin(engine, project, root)
    (root / "README.md").write_text("docs\n")
    assert stop(engine, project) == {}


def test_no_change_is_not_blocked(git_project):
    engine, root, project = git_project
    begin(engine, project, root)
    assert stop(engine, project) == {}


def test_updated_note_passes(git_project, write_resume):
    engine, root, project = git_project
    begin(engine, project, root)
    edit(root)
    write_resume(root)
    assert stop(engine, project) == {}
    assert continuity.turn_state(engine, project, "claude-code", S)["updated"] is True


def test_changelog_line_required_after_the_check_passes(git_project, write_resume):
    engine, root, project = git_project
    passing_check(engine, project, root)
    write_resume(root)
    verified(engine, project)
    out = stop(engine, project)
    assert out["decision"] == "block"
    assert "`- [Area] what changed`" in out["reason"] and "no new entry" in out["reason"]
    assert "resume note" not in out["reason"]


def test_changelog_line_in_area_form_passes(git_project, write_resume):
    engine, root, project = git_project
    passing_check(engine, project, root)
    write_resume(root)
    add_changelog(root, "- [Hooks] record check blocks once")
    verified(engine, project)
    assert stop(engine, project) == {}


def test_changelog_line_in_the_wrong_form_still_blocks(git_project, write_resume):
    engine, root, project = git_project
    passing_check(engine, project, root)
    write_resume(root)
    add_changelog(root, "- record check blocks once")
    verified(engine, project)
    out = stop(engine, project)
    assert out["decision"] == "block"
    assert changelog_format.problems((root / "CHANGELOG.md").read_text())[0] in out["reason"]


def test_format_rule_comes_from_changelog_format(git_project, write_resume, monkeypatch):
    engine, root, project = git_project
    passing_check(engine, project, root)
    write_resume(root)
    add_changelog(root, "- [Hooks] looks fine")
    verified(engine, project)
    monkeypatch.setattr(changelog_format, "problems", lambda text: ["stub problem"])
    out = stop(engine, project)
    assert out["decision"] == "block" and "stub problem" in out["reason"]


def test_one_block_names_both_missing_records(git_project):
    engine, root, project = git_project
    passing_check(engine, project, root)
    verified(engine, project)
    first = stop(engine, project)
    assert first["decision"] == "block"
    assert "resume note" in first["reason"] and "CHANGELOG.md" in first["reason"]
    second = stop(engine, project)
    assert "decision" not in second
    message = second["systemMessage"]
    assert "a resume-note update" in message and "a CHANGELOG `- [Area]` line" in message


def test_no_changelog_file_means_no_changelog_requirement(git_project, git, write_resume):
    engine, root, project = git_project
    (root / "CHANGELOG.md").unlink()
    git(root, "commit", "-qam", "drop changelog")
    passing_check(engine, project, root)
    write_resume(root)
    verified(engine, project)
    assert stop(engine, project) == {}


def test_without_a_passing_check_no_changelog_line_is_required(git_project, write_resume):
    engine, root, project = git_project
    begin(engine, project, root)
    edit(root)
    write_resume(root)
    assert stop(engine, project) == {}


def test_record_check_is_skipped_without_git(tmp_path, engine):
    plain = tmp_path / "plain"
    plain.mkdir()
    project = engine.register(plain)["project_id"]
    verify_gate.begin_turn(engine, project, "codex", S, "t1", str(plain))
    continuity.begin_turn(engine, project, "codex", S, str(plain))
    (plain / "a.py").write_text("x = 1\n")
    assert continuity.check_stop(engine, project, "codex", S, {}) == {}


def test_new_turn_resets_the_block(git_project):
    engine, root, project = git_project
    begin(engine, project, root, turn="t1")
    edit(root)
    assert stop(engine, project)["decision"] == "block"
    begin(engine, project, root, turn="t2")
    (root / "src" / "a.py").write_text("x = 3\n")
    assert stop(engine, project)["decision"] == "block"


def test_unsafe_note_path_never_blocks_for_the_resume_note(git_project):
    engine, root, project = git_project
    begin(engine, project, root)
    edit(root)
    held = continuity.turn_state(engine, project, "claude-code", S)
    held["path"] = None
    continuity._save(engine, project, "claude-code", S, held)
    assert stop(engine, project) == {}


def ready(engine, project, root, write_resume):
    passing_check(engine, project, root)
    write_resume(root)


def test_entry_under_a_released_section_does_not_count(git_project, write_resume):
    engine, root, project = git_project
    ready(engine, project, root, write_resume)
    add_changelog(root, "\n## [1.0.0]\n- [Hooks] filed in the wrong place")
    verified(engine, project)
    out = stop(engine, project)
    assert out["decision"] == "block" and "no new entry" in out["reason"]


def test_rewording_an_unreleased_entry_counts_as_a_new_entry(git_project, git, write_resume):
    engine, root, project = git_project
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n- [Hooks] first draft\n")
    git(root, "commit", "-qam", "seed entry")
    ready(engine, project, root, write_resume)
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n- [Hooks] second draft\n")
    verified(engine, project)
    assert stop(engine, project) == {}  # accepted: a reworded line is a new string


def test_an_unchanged_entry_is_not_new(git_project, git, write_resume):
    engine, root, project = git_project
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n- [Hooks] old\n")
    git(root, "commit", "-qam", "seed entry")
    ready(engine, project, root, write_resume)
    add_changelog(root, "\n## [0.9.0]\n- [Hooks] released")
    verified(engine, project)
    assert stop(engine, project)["decision"] == "block"


def test_untracked_changelog_untouched_this_turn_blocks(git_project, git, write_resume):
    engine, root, project = git_project
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n- [Hooks] old\n")
    git(root, "rm", "-q", "--cached", "CHANGELOG.md")
    git(root, "commit", "-qm", "untrack changelog")
    ready(engine, project, root, write_resume)
    verified(engine, project)
    out = stop(engine, project)
    assert out["decision"] == "block" and "no new entry" in out["reason"]


def test_changelog_created_this_turn_with_an_entry_passes(git_project, git, write_resume):
    engine, root, project = git_project
    git(root, "rm", "-q", "CHANGELOG.md")
    git(root, "commit", "-qm", "drop changelog")
    ready(engine, project, root, write_resume)
    (root / "CHANGELOG.md").write_text("# Changelog\n\n## [Unreleased]\n- [Hooks] new file\n")
    verified(engine, project)
    assert stop(engine, project) == {}


def test_star_bullet_counts_as_an_entry(git_project, write_resume):
    engine, root, project = git_project
    ready(engine, project, root, write_resume)
    add_changelog(root, "* [Hooks] star bullet")
    verified(engine, project)
    out = stop(engine, project)
    # Entry detected; the format rule (changelog_format.problems) still judges the star form.
    assert "no new entry" not in out.get("reason", "")


def test_malformed_line_reason_mentions_older_lines(git_project, write_resume):
    engine, root, project = git_project
    ready(engine, project, root, write_resume)
    add_changelog(root, "- no area here")
    verified(engine, project)
    assert "fix any older malformed lines too" in stop(engine, project)["reason"]


def test_note_saved_on_the_first_stop_stays_updated_on_the_second(git_project, write_resume):
    engine, root, project = git_project
    ready(engine, project, root, write_resume)
    verified(engine, project)
    assert stop(engine, project)["decision"] == "block"
    second = stop(engine, project)
    assert "resume" not in second["systemMessage"]
    assert "a CHANGELOG `- [Area]` line" in second["systemMessage"]


@pytest.fixture
def later_parts(monkeypatch):
    """Stand-ins for health (P6), the code graph and switch (P5) and the profile (P3)."""
    health = types.SimpleNamespace(failures_for_card=lambda: ["hooks not registered: ./setup.sh"])
    monkeypatch.setitem(sys.modules, "project_context.health", health)
    monkeypatch.setattr(retrieval, "context_paused", lambda root: False, raising=False)
    monkeypatch.setattr(
        retrieval, "code_graph_pointer", lambda root: "Code graph: layer overview", raising=False
    )
    monkeypatch.setattr(
        knowledge, "profile_text", lambda engine, project: "Prefers short reports.", raising=False
    )
    return health


def card(engine, project, source, session=S, client="claude-code"):
    return continuity.session_card(engine, project, client, session, source)


def noted(engine, project, root, write_resume, **kwargs):
    begin(engine, project, root)
    write_resume(root, **kwargs)
    save(engine, project)


def fake_key():
    """A multi-line private key block, built at runtime so no literal key is in the file."""
    head = "-----BEGIN " + "RSA PRIVATE KEY-----"
    foot = "-----END " + "RSA PRIVATE KEY-----"
    return "\n".join([head, "QUJD" * 10, "REVG" * 10, foot])


def whole_markers_only(text):
    return text.count("[REDACTED") == len(re.findall(r"\[REDACTED(?::[a-z-]+)?\]", text))


def test_startup_card_is_short_and_complete(
    git_project, fake_spaces, later_parts, write_resume, git
):
    engine, root, project = git_project
    noted(engine, project, root, write_resume, goal="g" * 5000, extra={"Open questions": "Port?"})
    git(root, "commit", "-qam", "ignore")  # registering the project edited .gitignore
    edit(root)
    text = card(engine, project, "startup")
    assert len(text) <= continuity.CARD_LIMIT
    assert text.startswith("SESSION CARD (startup) · space personal · branch main")
    for expected in (
        "Uncommitted changes: 1",
        "Open questions: Port?",
        "Health problems: hooks not registered: ./setup.sh",
        "Code graph: layer overview",
        "Profile: Prefers short reports.",
    ):
        assert expected in text


def test_card_says_when_lookups_are_paused(git_project, fake_spaces, later_parts, monkeypatch):
    engine, _, project = git_project
    monkeypatch.setattr(retrieval, "context_paused", lambda root: True, raising=False)
    assert "Lookups paused" in card(engine, project, "startup")


def test_card_paused_line_is_accurate_for_each_real_switch(
    git_project, fake_spaces, monkeypatch, tmp_path
):
    engine, _, project = git_project
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("PROJECT_CONTEXT_OFF", raising=False)
    assert "Lookups paused" not in card(engine, project, "startup")
    (tmp_path / "home/.project-context").mkdir(parents=True)
    (tmp_path / "home/.project-context/context-off").write_text("")
    text = card(engine, project, "startup")
    assert "Lookups paused: per-prompt context is switched off." in text
    assert "this project" not in text


def test_resume_card_shows_next_step_and_changes_since_last_turn(
    git_project, fake_spaces, later_parts, write_resume, git
):
    engine, root, project = git_project
    noted(engine, project, root, write_resume, goal="only on the full note")
    session_log.record_turn(engine, project, "claude-code", S, {}, "passed", True)
    edit(root)
    git(root, "commit", "-qam", "more")
    text = card(engine, project, "resume")
    assert "Next step: run the suite" in text
    assert "Since your last turn: 1 new commit(s), 0 uncommitted change(s)." in text
    assert "only on the full note" not in text


@pytest.mark.parametrize("source", ["clear", "compact"])
def test_clear_and_compact_cards_carry_the_full_note(
    git_project, fake_spaces, later_parts, write_resume, source
):
    engine, root, project = git_project
    noted(engine, project, root, write_resume, extra={"Exact commands": "uv run pytest -q"})
    text = card(engine, project, source)
    assert "## Goal\nship it" in text and "uv run pytest -q" in text


def test_fork_card_names_the_writing_session(git_project, fake_spaces, later_parts, write_resume):
    engine, root, project = git_project
    begin(engine, project, root, session="parent")
    write_resume(root, goal="parent plan")
    save(engine, project, session="parent")
    text = card(engine, project, "fork", session="child", client="codex")
    assert "parent plan" in text and "written by session parent" in text


def test_fork_card_shows_a_keyed_session_id(git_project, fake_spaces, later_parts, write_resume):
    engine, root, project = git_project
    raw = "AKIA" + "ABCDEFGHIJKLMNOP"
    begin(engine, project, root, session=raw)
    write_resume(root, goal="parent plan")
    save(engine, project, session=raw)
    text = card(engine, project, "fork", session="child")
    assert raw not in text and keyed(raw) in text


@pytest.mark.parametrize("source", ["startup", "resume", "clear", "compact", "fork"])
def test_every_card_fits_the_limit(git_project, fake_spaces, later_parts, write_resume, source):
    engine, root, project = git_project
    long = {"Done": "d" * 4000, "Next step": "n" * 4000, "Open questions": "q" * 4000}
    noted(engine, project, root, write_resume, goal="g" * 4000, extra=long)
    assert len(card(engine, project, source)) <= continuity.CARD_LIMIT


def test_card_renders_without_later_parts(git_project, fake_spaces, monkeypatch):
    engine, _, project = git_project
    monkeypatch.setitem(sys.modules, "project_context.health", None)
    for name in ("context_paused", "code_graph_pointer"):
        monkeypatch.delattr(retrieval, name, raising=False)
    monkeypatch.delattr(knowledge, "profile_text", raising=False)
    text = card(engine, project, "startup")
    assert text.startswith("SESSION CARD (startup)") and "No resume note yet" in text


def test_a_failing_source_is_a_visible_card_line(
    git_project, fake_spaces, later_parts, monkeypatch
):
    engine, _, project = git_project

    def broken():
        raise RuntimeError("boom /private/path")

    monkeypatch.setattr(later_parts, "failures_for_card", broken)
    text = card(engine, project, "startup")
    assert "Health status unavailable (RuntimeError)" in text
    assert "boom" not in text and "/private/path" not in text


def test_git_failures_never_raise(git_project, fake_spaces, later_parts, monkeypatch):
    engine, _, project = git_project

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 3)

    monkeypatch.setattr(git_tools, "run", slow)
    for source in ("startup", "resume", "clear", "compact", "fork"):
        assert card(engine, project, source).startswith(f"SESSION CARD ({source})")


def test_card_never_raises_when_the_project_is_unknown(fake_spaces, later_parts, tmp_path):
    engine = Engine(tmp_path / "other-registry")
    text = card(engine, "missing-project", "startup")
    assert text.startswith("SESSION CARD (startup)") and "unavailable (" in text


def test_profile_is_the_pinned_spaces_own(git_project, fake_spaces, later_parts, monkeypatch):
    engine, _, project = git_project
    space, spaces = fake_spaces
    company = spaces.make_space("acme", "company", space.root.parent / "Acme")
    calls = []

    def profile(engine, project):
        calls.append(project)
        return "Profile (confirmed):\n- own fact"

    monkeypatch.setattr(knowledge, "profile_text", profile)
    assert "own fact" in card(engine, project, "startup")
    # A session pinned to another space than the project's gets no profile at all.
    monkeypatch.setattr(spaces, "pinned_space", lambda e, p, c, s: company)
    calls.clear()
    assert "Profile" not in card(engine, project, "startup")
    assert calls == []
    # Both ways: a company-pinned session in a company project still gets its own space's profile.
    monkeypatch.setattr(spaces, "space_for_path", lambda path: company)
    assert "own fact" in card(engine, project, "startup")


def test_a_sealed_session_gets_no_profile_and_no_other_data(
    git_project, fake_spaces, later_parts, write_resume, monkeypatch
):
    engine, root, project = git_project
    space, spaces = fake_spaces
    noted(engine, project, root, write_resume, goal="walled goal")
    monkeypatch.setattr(
        knowledge, "profile_text", lambda e, p: pytest.fail("a sealed session reads no profile")
    )
    sealed = spaces.make_space("invalid:pin-corrupt", "company", space.root)
    monkeypatch.setattr(spaces, "pinned_space", lambda e, p, c, s: sealed)
    for source in ("startup", "resume", "clear", "compact", "fork"):
        text = card(engine, project, source)
        assert "invalid:" not in text and "sealed" in text
        for hidden in ("Profile", "walled goal", "Health problems", "Code graph"):
            assert hidden not in text


def test_a_failing_pin_lookup_gives_no_profile(git_project, fake_spaces, later_parts, monkeypatch):
    engine, _, project = git_project
    _, spaces = fake_spaces

    def broken(*args):
        raise OSError("pin store")

    monkeypatch.setattr(spaces, "pinned_space", broken)
    monkeypatch.setattr(
        knowledge, "profile_text", lambda e, p: pytest.fail("no profile without a known pin")
    )
    assert "Profile" not in card(engine, project, "startup")


def test_secrets_in_note_questions_and_profile_never_reach_the_card(
    git_project, fake_spaces, later_parts, write_resume, monkeypatch
):
    engine, root, project = git_project
    key = fake_key()
    noted(
        engine,
        project,
        root,
        write_resume,
        goal=key,
        extra={"Open questions": f"which one?\n{key}", "Next step": key},
    )
    monkeypatch.setattr(knowledge, "profile_text", lambda e, p: f"- likes\n{key}")
    for source in ("startup", "resume", "clear", "compact", "fork"):
        text = card(engine, project, source)
        assert "QUJD" not in text and "REVG" not in text and "PRIVATE KEY" not in text


def test_a_clip_never_cuts_a_redaction_marker(
    git_project, fake_spaces, later_parts, write_resume, monkeypatch
):
    engine, root, project = git_project
    key = fake_key()
    for pad in range(880, 900):  # sweep the marker across the 900 / 300 clip points
        noted(engine, project, root, write_resume, goal="x" * pad + key + "tail")
        for source in ("startup", "clear"):
            assert whole_markers_only(card(engine, project, source))
    noted(engine, project, root, write_resume, extra={"Open questions": "q" * 290 + key})
    assert whole_markers_only(card(engine, project, "startup"))
    monkeypatch.setattr(knowledge, "profile_text", lambda e, p: "p" * 290 + key)
    assert whole_markers_only(card(engine, project, "startup"))


def test_the_note_is_read_with_the_session_logs_size_cap(
    git_project, fake_spaces, later_parts, write_resume, monkeypatch
):
    engine, root, project = git_project
    noted(engine, project, root, write_resume, extra={"Exact commands": "c" * 5000})
    seen = []
    real = session_log.read_note

    def spy(path):
        seen.append(path)
        return real(path)

    monkeypatch.setattr(session_log, "read_note", spy)
    card(engine, project, "clear")
    assert seen


def test_a_sealed_card_names_no_branch_or_folder_and_makes_no_git_call(
    git_project, fake_spaces, later_parts, git, monkeypatch
):
    engine, root, project = git_project
    git(root, "checkout", "-qb", "feat-hiddenbranch")
    _, spaces = fake_spaces
    sealed = spaces.make_space("invalid:" + str(root / "walledfolder"), "company", root)
    monkeypatch.setattr(spaces, "pinned_space", lambda e, p, c, s: sealed)

    def forbidden(*args, **kwargs):
        raise AssertionError("a sealed card makes no git or project lookup")

    for name in ("run", "toplevel", "branch_label", "head_sha", "checkout_dir"):
        monkeypatch.setattr(git_tools, name, forbidden)
    monkeypatch.setattr(engine, "project_root", forbidden)
    for source in ("startup", "resume", "clear", "compact", "fork"):
        text = card(engine, project, source)
        assert text.startswith(f"SESSION CARD ({source})") and "sealed" in text
        for hidden in ("hiddenbranch", "walledfolder", str(root), "invalid:"):
            assert hidden not in text


@pytest.fixture
def extra_parts(tmp_path, monkeypatch):
    """Let a test add a `project_context.health` module file that the import finds.

    The folder goes first on the package path, so its file shadows the real health module."""

    folder = tmp_path / "extra"
    folder.mkdir()
    monkeypatch.setattr(project_context, "__path__", [str(folder), *project_context.__path__])
    monkeypatch.delitem(sys.modules, "project_context.health", raising=False)

    importlib.invalidate_caches()
    yield folder
    sys.modules.pop("project_context.health", None)


@pytest.mark.parametrize(
    ("source", "name"),
    [
        ("raise RuntimeError('boom /private/path')", "RuntimeError"),
        ("def broken(:\n", "SyntaxError"),
        ("import a_dependency_that_is_not_installed_xyz\n", "ModuleNotFoundError"),
    ],
)
def test_a_module_that_fails_to_import_is_a_visible_line(
    git_project, fake_spaces, later_parts, write_resume, extra_parts, monkeypatch, source, name
):
    engine, root, project = git_project
    (extra_parts / "health.py").write_text(source)
    noted(engine, project, root, write_resume)
    text = card(engine, project, "startup")
    assert f"Health status unavailable ({name})" in text
    assert "boom" not in text and "/private/path" not in text
    assert "Code graph: layer overview" in text and "Profile: " in text  # the rest survives


def test_a_missing_function_in_an_existing_module_is_a_visible_notice(
    git_project, fake_spaces, later_parts, monkeypatch
):
    engine, _, project = git_project
    monkeypatch.delattr(retrieval, "code_graph_pointer")
    text = card(engine, project, "startup")
    assert "Code graph unavailable (AttributeError)" in text
    assert text.startswith("SESSION CARD (startup)")


def test_clear_and_compact_put_next_step_and_commands_before_a_long_goal(
    git_project, fake_spaces, later_parts, write_resume
):
    engine, root, project = git_project
    extra = {"Exact commands": "uv run pytest -q", "Next step": "do the thing"}
    noted(engine, project, root, write_resume, goal="g" * 6000, extra=extra)
    for source in ("clear", "compact", "fork"):
        text = card(engine, project, source)
        assert "Next step: do the thing" in text and "Exact commands: uv run pytest -q" in text
        assert len(text) <= continuity.CARD_LIMIT


def test_the_branch_label_is_read_as_a_known_repository(
    git_project, fake_spaces, later_parts, monkeypatch
):
    engine, _, project = git_project
    seen = []
    real = git_tools.branch_label

    def spy(path, *args, **kwargs):
        seen.append(kwargs)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(git_tools, "branch_label", spy)
    card(engine, project, "startup")
    assert seen and all(kwargs.get("known_repo") is True for kwargs in seen)


def record_profile_fact(engine, project, text):
    event = engine.record_event(
        project,
        {"source": "codex", "session_id": "x", "source_id": "p1", "role": "user", "body": text},
    )["event_id"]
    engine.record_record(
        project, "requirement", text, [event], "confirmed", body=text, subject_key="profile:x"
    )


def test_the_real_profile_shows_once_without_a_doubled_prefix(git_project, fake_spaces):
    engine, _, project = git_project
    record_profile_fact(engine, project, "Keep reports short")
    text = card(engine, project, "startup")
    assert "Profile: - Keep reports short" in text and "Profile: Profile" not in text


def test_a_personal_pin_on_a_company_project_gets_no_profile(git_project, fake_spaces, monkeypatch):
    engine, _, project = git_project
    record_profile_fact(engine, project, "Acme only secret preference")
    space, spaces = fake_spaces
    company = spaces.make_space("acme", "company", space.root.parent / "Acme")
    monkeypatch.setattr(spaces, "space_for_path", lambda path: company)  # project is Acme's
    monkeypatch.setattr(spaces, "pinned_space", lambda e, p, c, s: space)  # session is personal
    real = knowledge.profile_text
    calls = []

    def spy(*args):
        calls.append(args)
        return real(*args)

    monkeypatch.setattr(knowledge, "profile_text", spy)
    text = card(engine, project, "startup")
    assert calls == [] and "Acme only" not in text and "Profile" not in text


def test_a_secret_looking_branch_finds_its_note_and_is_redacted(
    git_project, fake_spaces, later_parts, monkeypatch, write_resume
):
    """Final fix C4: the note path uses the raw branch (as begin_turn does); only the text
    shown on the card is redacted."""
    engine, root, project = git_project
    branch = "feat/sk-" + "Zq9xW3" * 8
    monkeypatch.setattr(git_tools, "branch_label", lambda *args, **kwargs: branch)
    write_resume(root, goal="ship the raw-branch note", branch=branch)
    text = card(engine, project, "startup")
    assert "ship the raw-branch note" in text
    assert "No resume note yet" not in text
    assert "Zq9xW3" * 8 not in text
