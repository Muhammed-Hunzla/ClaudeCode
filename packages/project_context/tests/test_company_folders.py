"""Task 9 (ADR 0015): company folders inside the repos folder, per-repo personal notes, moves.

The work root here is a repos folder (like ~/Documents/GitHub): company folders with a
`.company` marker hold that company's repos, and personal repos sit directly in it. There is
no `Personal` folder. Fixture: `repos` in conftest.py.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from helpers import add_event, git_init, prompt_context, run_hook

from project_context import (
    cli,
    docs_index,
    health,
    retrieval,
    session_log,
    space_layout,
    spaces,
)
from project_context.identity import Identity

# --- A. a work root that holds personal repos and company folders ---------------------------


def test_personal_repo_directly_under_the_work_root_is_personal_and_usable(repos):
    mine = repos.folders["mine"]
    assert spaces.space_for_path(mine).id == "personal"
    assert spaces.cli_base_refusal(mine) is None
    assert spaces.cli_base_refusal(mine / "src") is None
    # The work root itself is reachable by every space: refused, as are its parents.
    assert spaces.cli_base_refusal(repos.root) is not None
    assert spaces.cli_base_refusal(repos.root.parent) is not None
    assert spaces.space_for_path(repos.folders["web"]).id == "acme"
    add_event(repos.engine, repos.ids["mine"], "violet launch checklist for my side project")
    text = prompt_context(repos.engine, mine, "what is on the violet launch checklist again")
    assert repos.engine.space.id == "personal"
    assert "violet launch checklist" in text


def test_cli_runs_from_a_personal_repo_under_the_work_root_but_not_the_work_root(
    repos, monkeypatch, capsys
):
    add_event(repos.engine, repos.ids["mine"], "violet personal fact")
    monkeypatch.chdir(repos.folders["mine"])
    argv = ["--registry", str(repos.registry), "search", repos.ids["mine"], "violet"]
    assert cli.main(argv) == 0
    assert "violet personal fact" in capsys.readouterr().out
    monkeypatch.chdir(repos.root)
    assert cli.main(argv) != 0
    assert "Refused" in capsys.readouterr().err


def test_the_work_root_is_never_enrolled(repos):
    before = Identity.projects(repos.engine)
    prompt_context(
        repos.engine, repos.root, "anything about the repos folder at all", session="root"
    )
    assert Identity.projects(repos.engine) == before
    assert not (repos.root / ".project-memory").exists()
    assert not (repos.root / ".gitignore").exists()


# --- B. no Personal folder; personal notes and people live in each repo ----------------------


def test_a_personal_session_never_creates_a_personal_folder(repos):
    mine = repos.folders["mine"]
    prompt_context(repos.engine, mine, "start some personal work on the side project now")
    run_hook(repos.engine, "Stop", mine, last_assistant_message="done")
    assert not (repos.root / space_layout.PERSONAL_FOLDER).exists()
    stamp = datetime.now(UTC).date().isoformat()
    note = mine / ".project-memory" / "notes" / "daily" / f"{stamp}.md"
    assert note.is_file()
    assert "mine-app" in note.read_text()
    assert not (repos.folders["mine2"] / ".project-memory" / "notes").exists()


def test_personal_daily_note_lists_only_its_own_repo(repos):
    e = repos.engine
    spaces.pin_space(None, None, "codex", "a", str(repos.folders["mine"]))
    spaces.pin_space(None, None, "codex", "b", str(repos.folders["mine2"]))
    session_log.record_turn(e, repos.ids["mine"], "codex", "a", {"turn_id": "1"}, "passed", False)
    session_log.record_turn(e, repos.ids["mine2"], "codex", "b", {"turn_id": "2"}, "failed", False)
    space = spaces.space_for_path(repos.folders["mine"])
    today = datetime.now(UTC).date()
    path = session_log.render_daily(e, space, today, project_id=repos.ids["mine"])
    assert path.parent == repos.folders["mine"] / ".project-memory" / "notes" / "daily"
    text = path.read_text()
    assert "mine-app" in text and "mine2-app" not in text


def test_space_new_personal_creates_nothing_and_list_shows_no_personal_folder(repos):
    result = spaces.create_space("personal")
    assert result["kind"] == "personal" and result["root"] is None
    assert not (repos.root / space_layout.PERSONAL_FOLDER).exists()
    listed = {entry["id"]: entry for entry in spaces.describe_spaces()}
    assert listed["personal"]["root"] is None
    assert listed["acme"]["root"] == str(repos.root / "Acme")


def test_personal_people_are_indexed_into_their_own_repo_only(repos):
    e = repos.engine
    people = repos.folders["mine"] / ".project-memory" / "people"
    people.mkdir(parents=True)
    (people / "jane.md").write_text(
        "# Jane Doe\n\nScope: side project\n\n## Role\n\nOwns the invoice export pipeline.\n"
    )
    assert docs_index.refresh_people(e, repos.ids["mine"]) == 1
    assert docs_index.refresh_people(e, repos.ids["mine2"]) == 0
    hits = docs_index.search(e, repos.ids["mine"], "invoice export pipeline", 5, "person")
    assert [hit.kind for hit in hits] == ["person"]
    assert docs_index.search(e, repos.ids["mine2"], "invoice export pipeline", 5, "person") == []


def test_company_people_stay_shared_by_the_company_repos(repos):
    e = repos.engine
    people = repos.root / "Acme" / "people"
    people.mkdir()
    (people / "bob.md").write_text("# Bob\n\nScope: Acme\n\n## Role\n\nRuns the billing desk.\n")
    assert docs_index.refresh_people(e, repos.ids["web"]) == 1
    assert docs_index.refresh_people(e, repos.ids["api"]) == 1
    assert docs_index.refresh_people(e, repos.ids["beta"]) == 0
    assert docs_index.refresh_people(e, repos.ids["mine"]) == 0


def test_doctor_reports_an_old_personal_folder_with_files_once(repos, monkeypatch):
    assert health.check_legacy_personal().ok
    assert "no old" in health.check_legacy_personal().detail
    assert "Personal" not in health.check_legacy_personal().detail
    old = repos.home / "Work" / space_layout.PERSONAL_FOLDER
    (old / "notes").mkdir(parents=True)
    (old / "notes" / "a.md").write_text("x\n")
    (old / "people").mkdir()
    (old / "people" / "b.md").write_text("y\n")
    result = health.check_legacy_personal()
    assert result.ok  # advice, never a failure
    assert "~/Work/Personal holds 2 file" in result.detail and str(repos.home) not in result.detail
    assert "move" in result.fix.lower() and old.is_dir()  # reported, never moved
    assert "legacy_personal" in health.CHECKS


# --- D. moving a personal repo into a company folder -----------------------------------------


def test_moving_a_repo_into_a_company_keeps_its_memory_and_chats(repos, monkeypatch):
    e = repos.engine
    mine = repos.folders["mine"]
    project = repos.ids["mine"]
    add_event(e, project, "violet migration notes before the move")
    e.bind_session("codex", "open-chat", project)
    monkeypatch.setattr(spaces, "_generate_settings", lambda: "generated")
    spaces.create_space("gamma", "Gamma")
    target = repos.root / "Gamma" / "mine"
    mine.rename(target)
    e.space = spaces.space_for_path(target)
    assert e.space.id == "gamma"
    result = e.register(target)
    assert result["project_id"] == project
    rows = [p for p in Identity.projects(e) if p["project_id"] == project]
    assert rows == [{"project_id": project, "root": str(target.resolve()), "name": "mine"}]
    packet = e.search_context(project, "violet migration")
    assert any("before the move" in row["body"] for row in packet["evidence"])
    resolved = e.resolve_project("codex", "open-chat")
    assert resolved["root"] == str(target.resolve())
    assert e.project_root(project) == target.resolve()
    personal = spaces.space_for_path(repos.folders["mine2"])
    assert project not in retrieval.space_projects(e, personal)


# --- review 9 (I1): walls name every personal location; doctor reports stale walls ------------


def _write_walls(repos):
    """What an install writes for each company (Claude deny list, Codex profile), from the
    same space_layout.wall_inputs the installer uses."""
    found = space_layout.wall_inputs(repos.root, None)
    for space in found.spaces:
        if space["kind"] != "company":
            continue
        root = Path(space["root"])
        wall = space_layout.claude_wall(space, found.spaces, found.walled, found.personal)
        (root / ".claude").mkdir(exist_ok=True)
        permissions = dict(wall["values"], deny=wall["deny"])
        (root / ".claude" / "settings.json").write_text(json.dumps({"permissions": permissions}))
        (root / ".codex").mkdir(exist_ok=True)
        (root / ".codex" / "config.toml").write_text("")


def test_company_walls_written_before_the_fix_are_reported_stale(repos):
    # The review's scenario: the deny list held only Beta and the never-existing Personal.
    _write_walls(repos)  # Beta's walls are current; Acme's are rewritten the old way
    acme = repos.root / "Acme"
    old = [
        f"{tool}(//{str(repos.root / name).lstrip('/')}/**)"
        for name in ("Beta", "Personal")
        for tool in ("Read", "Edit", "Cd")
    ]
    permissions = {
        "blockReadsOutsideWorkingDirectories": True,
        "blockWritesOutsideWorkingDirectories": True,
        "deny": old,
    }
    (acme / ".claude" / "settings.json").write_text(json.dumps({"permissions": permissions}))
    result = health.check_wall_settings()
    assert not result.ok and "stale" in result.detail
    assert "space refresh" in result.fix
    for name in ("mine", "mine2"):  # counts only, never a personal path
        assert name not in result.detail and str(repos.root) not in result.detail


def test_doctor_reports_stale_walls_when_a_personal_repo_appears_later(repos):
    _write_walls(repos)
    assert health.check_wall_settings().ok
    git_init(repos.root / "later")
    result = health.check_wall_settings()
    assert not result.ok
    assert "1 personal location" in result.detail and "later" not in result.detail
    _write_walls(repos)  # the regeneration that space refresh, register or retire runs
    assert health.check_wall_settings().ok


def test_register_retire_and_space_refresh_regenerate_the_walls(repos, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(spaces, "_generate_settings", lambda: calls.append(1) or "generated")
    side = repos.home / "side"
    git_init(side)
    base = ["--registry", str(repos.registry)]
    monkeypatch.chdir(side)
    assert cli.main([*base, "register", str(side)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["walls"] == "generated" and calls == [1]
    # A company repo changes no personal location: nothing is regenerated.
    monkeypatch.chdir(repos.folders["web"])
    assert cli.main([*base, "register", str(repos.folders["web"])]) == 0
    assert "walls" not in json.loads(capsys.readouterr().out) and calls == [1]
    monkeypatch.chdir(side)
    assert cli.main([*base, "retire", out["project_id"], "--yes"]) == 0
    assert json.loads(capsys.readouterr().out)["walls"] == "generated" and calls == [1, 1]
    assert cli.main([*base, "space", "refresh"]) == 0
    assert json.loads(capsys.readouterr().out)["walls"] == "generated" and len(calls) == 3


def test_no_company_space_means_nothing_to_regenerate(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(spaces, "_generate_settings", lambda: calls.append(1) or "generated")
    root = tmp_path / "solo"
    git_init(root)
    monkeypatch.chdir(root)
    assert cli.main(["--registry", str(tmp_path / "registry"), "register", str(root)]) == 0
    assert "walls" not in json.loads(capsys.readouterr().out) and calls == []


# --- review 9 (I2): personal notes never travel into a company silently ----------------------


def _move_into_gamma(repos, monkeypatch):
    monkeypatch.setattr(spaces, "_generate_settings", lambda: "generated")
    spaces.create_space("gamma", "Gamma")
    target = repos.root / "Gamma" / "mine"
    repos.folders["mine"].rename(target)
    repos.engine.space = spaces.space_for_path(target)
    return target


def test_moving_a_repo_with_personal_notes_into_a_company_is_refused(repos, monkeypatch):
    e = repos.engine
    project = repos.ids["mine"]
    people = repos.folders["mine"] / ".project-memory" / "people"
    people.mkdir(parents=True)
    (people / "doctor.md").write_text("# Dr Who\n\nmy doctor\n")
    daily = repos.folders["mine"] / ".project-memory" / "notes" / "daily"
    daily.mkdir(parents=True)
    (daily / "2026-12-14.md").write_text("personal day\n")
    target = _move_into_gamma(repos, monkeypatch)
    try:
        e.register(target)
    except ValueError as error:
        message = str(error)
    else:
        raise AssertionError("register must refuse personal notes inside a company folder")
    assert "2 personal file(s)" in message and "Gamma" in message
    moved = repos.home / "_personal-notes-moved"
    assert "mv " in message and str(moved / "mine-") in message
    assert str(target / ".project-memory" / "people") in message
    assert str(target / ".project-memory" / "notes") in message
    # Nothing was repointed: the registry still names the old (missing) root.
    rows = [p for p in Identity.projects(e) if p["project_id"] == project]
    assert rows[0]["root"] == str(repos.folders["mine"].resolve())
    # Doctor flags the personal notes inside the company folder (counts only).
    result = health.check_company_personal_notes()
    assert not result.ok and "1 repo" in result.detail and "mine" not in result.detail
    assert "company_personal_notes" in health.CHECKS
    # Following the advice (moving both folders outside the work root) unblocks the register.
    destination = moved / "mine-test"
    destination.mkdir(parents=True)
    for name in ("people", "notes"):
        (target / ".project-memory" / name).rename(destination / name)
    assert e.register(target)["project_id"] == project
    assert health.check_company_personal_notes().ok


def test_empty_personal_note_folders_do_not_block_a_move(repos, monkeypatch):
    (repos.folders["mine"] / ".project-memory" / "notes" / "daily").mkdir(parents=True)
    target = _move_into_gamma(repos, monkeypatch)
    assert repos.engine.register(target)["project_id"] == repos.ids["mine"]


def test_personal_notes_stay_allowed_in_personal_repos(repos):
    people = repos.folders["mine2"] / ".project-memory" / "people"
    people.mkdir(parents=True)
    (people / "jane.md").write_text("# Jane\n")
    assert repos.engine.register(repos.folders["mine2"])["project_id"] == repos.ids["mine2"]
    assert health.check_company_personal_notes().ok


def test_doctor_checks_the_codex_profile_and_notes_the_fallback(repos):
    # Review 9 (I1): a Codex cabinet profile missing a personal deny line is stale too, and a
    # cabinet on the workspace-write fallback (no profile) is named in the detail.
    _write_walls(repos)
    found = space_layout.wall_inputs(repos.root, None)
    acme = next(space for space in found.spaces if space["id"] == "acme")
    cabinet = space_layout.cabinet("codex", repos.home, "acme") / "config.toml"
    cabinet.parent.mkdir(parents=True)
    lines = space_layout.codex_profile(acme, found.spaces, repos.home, found.walled, found.personal)
    cabinet.write_text("\n".join(lines) + "\n")
    assert health.check_wall_settings().ok
    mine = space_layout.codex_deny_line(str(repos.folders["mine"]))
    cabinet.write_text("\n".join(line for line in lines if line != mine) + "\n")
    result = health.check_wall_settings()
    assert not result.ok and "1 personal location" in result.detail
    cabinet.write_text('sandbox_mode = "workspace-write"\n')
    result = health.check_wall_settings()
    assert result.ok and "workspace-write fallback" in result.detail
