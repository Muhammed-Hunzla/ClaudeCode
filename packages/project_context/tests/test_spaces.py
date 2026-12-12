import json
import os
import pwd
import sqlite3
import stat
from pathlib import Path

import pytest

from project_context import space_layout, spaces


def test_state_dir_follows_home_and_is_private(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    state = spaces.state_dir()
    assert state == tmp_path / ".project-context" and state.is_dir()
    assert stat.S_IMODE(state.stat().st_mode) == 0o700


def test_work_root_env_then_config_then_default(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv(space_layout.WORK_ROOT_ENV)
    assert spaces.work_root() == home / "Work"
    (spaces.state_dir() / "config.toml").write_text('work_root = "~/Clients"  # moved\n')
    assert spaces.work_root() == home / "Clients"
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(tmp_path / "elsewhere"))
    assert spaces.work_root() == tmp_path / "elsewhere"


def test_list_spaces_reads_markers_and_always_has_personal(work_spaces):
    listed = {space.id: space for space in spaces.list_spaces()}
    assert sorted(listed) == ["acme", "beta", "personal"]
    acme = listed["acme"]
    assert (acme.kind, acme.root) == ("company", work_spaces.acme)
    assert acme.people_dir == work_spaces.acme / "people"
    assert acme.daily_dir == work_spaces.acme / "notes" / "daily"
    assert listed["personal"].kind == "personal"


def test_no_work_root_means_personal_only():
    assert [space.id for space in spaces.list_spaces()] == ["personal"]


def test_invalid_and_duplicate_markers(work_spaces):
    bad = work_spaces.root / "Gamma"
    bad.mkdir()
    (bad / ".company").write_text('id = "Bad Id"\n')
    twin = work_spaces.root / "Acme2"
    twin.mkdir()
    (twin / ".company").write_text(space_layout.marker_text("acme", "Acme two"))
    # Both folders sharing "acme" are walled; neither wins, and list and lookup agree.
    assert [space.id for space in spaces.list_spaces()] == ["beta", "personal"]
    walled = spaces.marker_space(bad / "x.txt")
    assert walled is not None and walled.kind == "company" and walled.id.startswith("invalid:")
    for folder in (work_spaces.acme, twin):
        assert spaces.space_for_path(folder / "x").id == "invalid:" + str(folder)
    assert spaces.space_for_path(work_spaces.beta / "repo").id == "beta"


def test_space_for_path_marker_and_realpath(work_spaces, tmp_path):
    nested = work_spaces.acme / "sub"
    nested.mkdir()
    (nested / ".company").write_text(space_layout.marker_text("acme-sub", "Sub"))
    assert spaces.space_for_path(nested / "file.py").id == "invalid:" + str(nested)
    assert spaces.space_for_path(work_spaces.acme / "repo/new/file.py").id == "acme"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (work_spaces.acme / "linked").symlink_to(elsewhere, target_is_directory=True)
    assert spaces.space_for_path(work_spaces.acme / "linked").id == "personal"


def test_same_space(work_spaces):
    assert spaces.same_space(work_spaces.acme / "repo", work_spaces.acme / "notes")
    assert not spaces.same_space(work_spaces.acme, work_spaces.beta)
    assert spaces.same_space(work_spaces.home / "Documents", work_spaces.personal)


def test_cabinet_dirs(work_spaces):
    acme = spaces.space_for_path(work_spaces.acme)
    assert spaces.cabinet_dirs(acme) == {
        "claude-code": work_spaces.home / ".claude-spaces/acme",
        "codex": work_spaces.home / ".codex-spaces/acme",
    }
    assert spaces.cabinet_dirs(spaces.personal_space()) == {}


def test_client_config_dir_honours_the_environment(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    assert spaces.client_config_dir("claude-code") == home / ".claude"
    assert spaces.client_config_dir("codex") == home / ".codex"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude-spaces/acme"))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex-spaces/acme"))
    assert spaces.client_config_dir("claude-code") == home / ".claude-spaces/acme"
    assert spaces.client_config_dir("codex") == home / ".codex-spaces/acme"


def test_main_client_home_never_returns_a_cabinet(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    cabinet = {"CLAUDE_CONFIG_DIR": str(home / ".claude-spaces/acme")}
    assert space_layout.main_client_home("claude-code", home, cabinet) == home / ".claude"
    moved = {"CLAUDE_CONFIG_DIR": str(tmp_path / "main-claude")}
    assert space_layout.main_client_home("claude-code", home, moved) == tmp_path / "main-claude"
    other = tmp_path / "other-profile"
    other.mkdir()
    assert space_layout.main_client_home("claude-code", other, moved) == other / ".claude"


def test_marker_round_trip(tmp_path):
    (tmp_path / ".company").write_text(space_layout.marker_text("acme", 'Acme "Inc"'))
    assert space_layout.read_marker(tmp_path) == {
        "id": "acme",
        "name": 'Acme "Inc"',
        "kind": "company",
        "root": str(tmp_path),
    }
    assert json.loads(json.dumps(space_layout.CLIENT_HOMES))["codex"][0] == "CODEX_HOME"


def test_valid_id_rejects_trailing_newline(work_spaces):
    assert space_layout.valid_id("acme")
    assert not space_layout.valid_id("acme\n")
    odd = work_spaces.root / "Odd"
    odd.mkdir()
    (odd / ".company").write_text('id = "acme-x\\n"\n')
    walled = spaces.marker_space(odd / "file")
    assert walled is not None and walled.id.startswith("invalid:")


def test_marker_that_is_not_a_regular_file_walls_the_folder(work_spaces):
    as_dir = work_spaces.root / "DirMarker"
    (as_dir / ".company").mkdir(parents=True)
    dangling = work_spaces.root / "Dangling"
    dangling.mkdir()
    (dangling / ".company").symlink_to(dangling / "missing")
    for folder in (as_dir, dangling):
        walled = spaces.space_for_path(folder / "x.txt")
        assert walled.kind == "company" and walled.id == "invalid:" + str(folder)


def test_autouse_fixture_isolates_home():
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    assert Path.home() != real_home
    assert Path(os.path.expanduser("~")) == Path.home()
    spaces.list_spaces()
    assert (Path.home() / ".project-context").is_dir()


def test_stray_markers_are_walled_off(work_spaces, tmp_path):
    cases = {
        "nested personal id": (
            work_spaces.acme / "p",
            space_layout.marker_text("personal", "P", "personal"),
        ),
        "nested other company id": (work_spaces.acme / "b", space_layout.marker_text("beta", "B")),
        "outside work root": (tmp_path / "outside", space_layout.marker_text("outside", "O")),
        "top-level personal id in the wrong folder": (
            work_spaces.root / "NotPersonal",
            space_layout.marker_text("personal", "N", "personal"),
        ),
    }
    for folder, text in cases.values():
        folder.mkdir()
        (folder / ".company").write_text(text)
    for label, (folder, _) in cases.items():
        assert spaces.space_for_path(folder / "f").id == "invalid:" + str(folder), label
        assert not spaces.same_space(folder, work_spaces.personal), label
    assert spaces.space_for_path(work_spaces.personal / "repo").id == "personal"
    assert spaces.space_for_path(work_spaces.beta / "repo").id == "beta"
    assert [space.id for space in spaces.list_spaces()] == ["acme", "beta", "personal"]


def test_legitimate_top_level_marker_still_works(work_spaces):
    acme = spaces.space_for_path(work_spaces.acme / "repo" / "new" / "f.py")
    assert (acme.id, acme.kind, acme.root) == ("acme", "company", work_spaces.acme)


def test_top_level_symlink_into_another_space_is_rejected(work_spaces):
    inner = work_spaces.acme / "repo"
    (inner / ".company").write_text(space_layout.marker_text("newco", "NewCo"))
    (work_spaces.root / "Hole").symlink_to(inner, target_is_directory=True)
    assert "newco" not in [space.id for space in spaces.list_spaces()]
    assert spaces.space_for_path(inner / "x").id == "invalid:" + str(inner)
    assert spaces.space_for_path(work_spaces.acme / "other").id == "acme"


def test_company_marker_in_personal_folder_is_walled(work_spaces):
    (work_spaces.personal / ".company").write_text(space_layout.marker_text("foo", "Foo"))
    listed = [space.id for space in spaces.list_spaces()]
    assert "foo" not in listed and listed.count("personal") == 1
    assert spaces.space_for_path(work_spaces.personal / "x").id == "invalid:" + str(
        work_spaces.personal
    )
    assert spaces.personal_space().id == "personal"


def test_case_variant_path_resolves_to_the_same_space(work_spaces):
    variant = work_spaces.root / "acme"
    if not variant.exists():
        pytest.skip("case-sensitive filesystem")
    assert spaces.space_for_path(variant / "repo").id == "acme"


def test_external_symlinked_company_folder_still_works(work_spaces, tmp_path):
    external = tmp_path / "external" / "Gamma"
    external.mkdir(parents=True)
    (external / ".company").write_text(space_layout.marker_text("gamma", "Gamma"))
    (work_spaces.root / "Gamma").symlink_to(external, target_is_directory=True)
    assert "gamma" in [space.id for space in spaces.list_spaces()]
    assert spaces.space_for_path(external / "repo" / "f").id == "gamma"
    assert spaces.space_for_path(work_spaces.root / "Gamma" / "f").id == "gamma"


def _ids():
    return [space.id for space in spaces.list_spaces()]


def test_marker_above_the_work_root_does_not_push_out_spaces(work_spaces):
    (work_spaces.home / ".company").write_text(space_layout.marker_text("up", "Up"))
    (work_spaces.root / "Up").symlink_to(work_spaces.home, target_is_directory=True)
    assert _ids() == ["acme", "beta", "personal"]
    assert spaces.space_for_path(work_spaces.acme / "x").id == "acme"
    assert spaces.space_for_path(work_spaces.beta / "x").id == "beta"
    assert spaces.space_for_path(work_spaces.personal / "x").id == "personal"
    # The stray marker on ~ walls the rest of ~ off; it never becomes the space "up".
    documents = spaces.space_for_path(work_spaces.home / "Documents" / "x")
    assert documents.id == "invalid:" + str(work_spaces.home)


def test_marker_on_a_grandparent_of_the_work_root_is_rejected(work_spaces, tmp_path):
    (tmp_path / ".company").write_text(space_layout.marker_text("big", "Big"))
    (work_spaces.root / "Big").symlink_to(tmp_path, target_is_directory=True)
    assert _ids() == ["acme", "beta", "personal"]
    assert spaces.space_for_path(work_spaces.acme / "x").id == "acme"
    assert spaces.space_for_path(work_spaces.beta / "x").id == "beta"


def test_symlink_to_the_work_root_itself_is_rejected(work_spaces):
    (work_spaces.root / ".company").write_text(space_layout.marker_text("rootco", "Root"))
    (work_spaces.root / "Self").symlink_to(work_spaces.root, target_is_directory=True)
    assert _ids() == ["acme", "beta", "personal"]
    assert spaces.space_for_path(work_spaces.acme / "x").id == "acme"
    unmarked = spaces.space_for_path(work_spaces.root / "Unmarked" / "x")
    assert unmarked.id == "invalid:" + str(work_spaces.root)


def test_nested_external_candidates_are_both_walled(work_spaces, tmp_path):
    ext = tmp_path / "ext"
    (ext / "G").mkdir(parents=True)
    (ext / ".company").write_text(space_layout.marker_text("extbig", "Ext"))
    (ext / "G" / ".company").write_text(space_layout.marker_text("gco", "G"))
    (work_spaces.root / "Gco").symlink_to(ext / "G", target_is_directory=True)
    (work_spaces.root / "ExtBig").symlink_to(ext, target_is_directory=True)
    assert _ids() == ["acme", "beta", "personal"]
    for path in (ext / "G" / "x", work_spaces.root / "Gco" / "x", ext / "y"):
        found = spaces.space_for_path(path)
        assert found.kind == "company" and found.id.startswith("invalid:"), path
    assert spaces.space_for_path(work_spaces.acme / "x").id == "acme"


def test_symlink_into_an_external_company_cannot_claim_part_of_it(work_spaces, tmp_path):
    g = tmp_path / "ext" / "G"
    (g / "sub").mkdir(parents=True)
    (g / ".company").write_text(space_layout.marker_text("gco", "G"))
    (work_spaces.root / "Gco").symlink_to(g, target_is_directory=True)
    assert _ids() == ["acme", "beta", "gco", "personal"]
    (g / "sub" / ".company").write_text(space_layout.marker_text("sub", "Sub"))
    (work_spaces.root / "Sub").symlink_to(g / "sub", target_is_directory=True)
    assert _ids() == ["acme", "beta", "personal"]
    for path in (g / "sub" / "secret", g / "x", work_spaces.root / "Sub" / "secret"):
        found = spaces.space_for_path(path)
        assert found.kind == "company" and found.id.startswith("invalid:"), path


def test_personal_symlinked_inside_an_external_company_is_walled(work_spaces, tmp_path):
    g = tmp_path / "ext" / "G"
    (g / "p").mkdir(parents=True)
    (g / ".company").write_text(space_layout.marker_text("gco", "G"))
    (g / "p" / ".company").write_text(space_layout.marker_text("personal", "P", "personal"))
    (work_spaces.root / "Gco").symlink_to(g, target_is_directory=True)
    (work_spaces.personal / ".company").unlink()
    (work_spaces.personal / "repo").rmdir()
    work_spaces.personal.rmdir()
    work_spaces.personal.symlink_to(g / "p", target_is_directory=True)
    assert _ids() == ["acme", "beta", "personal"]
    for path in (g / "p" / "x", work_spaces.personal / "x", g / "x"):
        found = spaces.space_for_path(path)
        assert found.kind == "company" and found.id.startswith("invalid:"), path
    assert spaces.space_for_path(work_spaces.home / "Documents" / "x").id == "personal"


def test_three_level_nesting_is_all_walled(work_spaces, tmp_path):
    a = tmp_path / "a"
    (a / "b" / "c").mkdir(parents=True)
    for folder, space_id in ((a, "la"), (a / "b", "lb"), (a / "b" / "c", "lc")):
        (folder / ".company").write_text(space_layout.marker_text(space_id, space_id))
    for name, folder in (("LA", a), ("LB", a / "b"), ("LC", a / "b" / "c")):
        (work_spaces.root / name).symlink_to(folder, target_is_directory=True)
    assert _ids() == ["acme", "beta", "personal"]
    for path in (a / "x", a / "b" / "x", a / "b" / "c" / "x"):
        found = spaces.space_for_path(path)
        assert found.kind == "company" and found.id.startswith("invalid:"), path


def test_dangling_top_level_symlink_is_walled(work_spaces, tmp_path):
    missing = tmp_path / "missing"
    (work_spaces.root / "Gone").symlink_to(missing, target_is_directory=True)
    assert _ids() == ["acme", "beta", "personal"]
    assert spaces.space_for_path(work_spaces.root / "Gone" / "x").id.startswith("invalid:")


@pytest.fixture
def chmod():
    """chmod that restores the original modes at teardown, so tmp cleanup works."""
    changed = []

    def apply(path, mode):
        changed.append((path, stat.S_IMODE(os.stat(path).st_mode)))
        os.chmod(path, mode)

    yield apply
    for path, mode in reversed(changed):
        os.chmod(path, mode)


not_root = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permission bits")


@not_root
@pytest.mark.parametrize("mode", [0o600, 0o300, 0o000])
def test_unreadable_company_folder_is_walled_not_personal(work_spaces, chmod, mode):
    chmod(work_spaces.acme, mode)
    assert _ids() == ["beta", "personal"]
    for path in (work_spaces.acme / "repo" / "x", work_spaces.acme / "x"):
        assert spaces.space_for_path(path).id == "invalid:" + str(work_spaces.acme)
    assert spaces.space_for_path(work_spaces.beta / "x").id == "beta"


@not_root
@pytest.mark.parametrize("mode", [0o600, 0o300, 0o000])
def test_unreadable_work_root_fails_closed(work_spaces, chmod, mode):
    chmod(work_spaces.root, mode)
    assert _ids() == ["personal"]
    for folder in (work_spaces.acme, work_spaces.beta, work_spaces.personal):
        found = spaces.space_for_path(folder / "repo" / "x")
        assert found.kind == "company" and found.id.startswith("invalid:"), folder
    assert spaces.space_for_path(work_spaces.home / "Documents" / "x").id == "personal"


def test_pin_is_per_client_and_session_and_outlives_the_marker(work_spaces, monkeypatch):
    pinned = spaces.pin_space(None, None, "codex", "s1", str(work_spaces.acme / "repo"))
    assert (pinned.id, pinned.kind) == ("acme", "company")
    assert (work_spaces.home / ".project-context/spaces.sqlite").is_file()
    assert spaces.pinned_space(None, None, "codex", "s1").id == "acme"
    assert spaces.pinned_space(None, None, "claude-code", "s1") is None
    assert spaces.pinned_space(None, None, "codex", "other") is None
    # Claude: CLAUDE_PROJECT_DIR (where the session started) wins over the hook cwd.
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(work_spaces.beta / "repo"))
    assert spaces.pin_space(None, None, "claude-code", "s2", str(work_spaces.acme)).id == "beta"
    # Removing the marker mid-session does not lift the wall for that session.
    (work_spaces.beta / ".company").unlink()
    kept = spaces.pinned_space(None, None, "claude-code", "s2")
    assert (kept.id, kept.kind) == ("beta", "company")
    assert spaces.pin_space(None, None, "codex", "s3", None).id == "personal"
    # Re-pinning replaces the record.
    assert spaces.pin_space(None, None, "codex", "s1", str(work_spaces.home)).id == "personal"
    assert spaces.pinned_space(None, None, "codex", "s1").id == "personal"


def test_pinning_inside_a_walled_folder_pins_the_invalid_id(work_spaces):
    stray = work_spaces.acme / "nested"
    stray.mkdir()
    (stray / ".company").write_text(space_layout.marker_text("beta", "B"))
    pinned = spaces.pin_space(None, None, "codex", "w1", str(stray / "repo"))
    assert pinned.id == "invalid:" + str(stray) and pinned.kind == "company"
    kept = spaces.pinned_space(None, None, "codex", "w1")
    assert kept == pinned
    assert kept.id != "personal"


def _write_pin_record(record_text):
    spaces.pin_space(None, None, "codex", "bad", None)
    db = sqlite3.connect(spaces.state_dir() / "spaces.sqlite")
    with db:
        db.execute("UPDATE pins SET record=? WHERE session='bad'", (record_text,))
    db.close()


@pytest.mark.parametrize(
    "record_text",
    [
        "{not json",
        "[]",
        "null",
        json.dumps({"id": "acme", "kind": "company"}),
        json.dumps({"id": "acme", "kind": "company", "root": "relative/dir"}),
        json.dumps({"id": "acme", "kind": "weird", "root": "/tmp"}),
        json.dumps({"id": 5, "kind": "company", "root": "/tmp"}),
        json.dumps({"id": "", "kind": "company", "root": "/tmp"}),
        json.dumps({"id": "acme", "kind": "company", "root": 7}),
    ],
)
def test_bad_pin_record_fails_closed(work_spaces, record_text):
    _write_pin_record(record_text)
    got = spaces.pinned_space(None, None, "codex", "bad")
    assert got is not None and got.id == "invalid:pin-corrupt" and got.kind == "company"


def test_missing_row_is_none(work_spaces):
    spaces.pin_space(None, None, "codex", "s1", None)
    assert spaces.pinned_space(None, None, "codex", "nope") is None


def test_corrupt_db_file_fails_closed(work_spaces):
    spaces.pin_space(None, None, "codex", "s1", str(work_spaces.acme))
    (spaces.state_dir() / "spaces.sqlite").write_bytes(b"garbage" * 200)
    assert spaces.pinned_space(None, None, "codex", "s1").id == "invalid:pin-corrupt"


@not_root
def test_unwritable_store_fails_closed(work_spaces, chmod):
    spaces.pin_space(None, None, "codex", "s1", str(work_spaces.acme))
    chmod(spaces.state_dir() / "spaces.sqlite", 0o000)
    got = spaces.pinned_space(None, None, "codex", "s1")
    # A store that cannot be opened is unavailable, not damaged (Task 15 fix round 1, M2).
    assert (got.id, got.kind) == (spaces.PIN_STORE_UNAVAILABLE, "company")


def test_stored_root_wins_over_live_root(work_spaces):
    spaces.pin_space(None, None, "codex", "s1", str(work_spaces.acme))
    stale = work_spaces.root / "Old"
    db = sqlite3.connect(spaces.state_dir() / "spaces.sqlite")
    with db:
        db.execute(
            "UPDATE pins SET record=?",
            (json.dumps({"id": "acme", "kind": "company", "root": str(stale)}),),
        )
    db.close()
    got = spaces.pinned_space(None, None, "codex", "s1")
    assert (got.id, got.root) == ("acme", stale)


def test_pin_db_is_private_and_state_dir_tightened(work_spaces):
    os.chmod(spaces.state_dir(), 0o755)
    spaces.pin_space(None, None, "codex", "s1", None)
    db_file = spaces.state_dir() / "spaces.sqlite"
    assert stat.S_IMODE(db_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(spaces.state_dir().stat().st_mode) == 0o700


def test_history_discovery_reads_the_active_client_folder(tmp_path, monkeypatch):
    from project_context.engine import Engine
    from project_context.imports import discover_history

    root = tmp_path / "app"
    root.mkdir()
    engine = Engine(tmp_path / "registry")
    project = engine.register(root)["project_id"]
    cabinet = tmp_path / "cabinet"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cabinet))
    encoded = "".join(c if c.isalnum() or c == "-" else "-" for c in str(root.resolve()))
    folder = cabinet / "projects" / encoded
    folder.mkdir(parents=True)
    (folder / "s.jsonl").write_text(
        json.dumps({"type": "user", "uuid": "u", "message": {"role": "user", "content": "ours"}})
    )
    assert [entry["client"] for entry in discover_history(engine, project)] == ["claude-code"]


def test_rules_budget_uses_the_shared_client_folder(tmp_path, monkeypatch):
    from project_context import rules_budget

    monkeypatch.setenv("HOME", str(tmp_path))
    # Final fix D2: the default also counts CLAUDE.md (and its @ imports, none here).
    home = tmp_path / ".claude"
    assert rules_budget.default_paths() == [home / "rules", home / "CLAUDE.md"]
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude-spaces/acme"))
    cabinet = tmp_path / ".claude-spaces/acme"
    assert rules_budget.default_paths() == [cabinet / "rules", cabinet / "CLAUDE.md"]


def test_no_hard_coded_client_folders_in_the_package():
    import re

    source = Path(spaces.__file__).parent
    pattern = re.compile(r"home\(\)\s*/\s*[\"']\.(?:claude|codex)\b")
    assert [p.name for p in source.glob("*.py") if pattern.search(p.read_text())] == []
