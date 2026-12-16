import json

import pytest

from project_context import cli, space_layout, spaces

_REAL_GENERATE = spaces._generate_settings


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(home / "Work"))
    calls = []
    monkeypatch.setattr(spaces, "_generate_settings", lambda: calls.append(1) or "generated")
    monkeypatch.setattr(spaces.shutil, "which", lambda name: None)
    return home, calls


def _run(tmp_path, capsys, *argv):
    code = cli.main(["--registry", str(tmp_path / "registry"), "space", *argv])
    captured = capsys.readouterr()
    return code, (json.loads(captured.out) if code == 0 else captured.err)


def test_space_new_creates_the_layout_and_generates_settings(home, tmp_path, capsys):
    home_dir, calls = home
    code, out = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 0
    root = home_dir / "Work/Acme"
    assert out["root"] == str(root) and out["kind"] == "company"
    assert space_layout.read_marker(root)["id"] == "acme"
    for sub in ("people", "notes", "notes/daily"):
        assert (root / sub).is_dir()
    assert out["settings"] == "generated" and calls == [1]
    assert "direnv not found" in out["direnv"] and "CLAUDE_CONFIG_DIR" in out["direnv"]
    code, listed = _run(tmp_path, capsys, "list")
    assert code == 0
    assert [(e["id"], e["kind"]) for e in listed] == [("acme", "company"), ("personal", "personal")]


def test_space_new_is_idempotent_and_refuses_conflicts(home, tmp_path, capsys):
    assert _run(tmp_path, capsys, "new", "acme", "--name", "Acme")[0] == 0
    assert _run(tmp_path, capsys, "new", "acme", "--name", "Acme")[0] == 0
    assert _run(tmp_path, capsys, "new", "other", "--name", "Acme")[0] == 1  # folder taken
    assert _run(tmp_path, capsys, "new", "acme", "--name", "Elsewhere")[0] == 1  # id taken
    assert _run(tmp_path, capsys, "new", "Bad Id")[0] == 1
    assert _run(tmp_path, capsys, "new", "x", "--name", "../escape")[0] == 1


def test_space_new_personal_creates_no_folder(home, tmp_path, capsys):
    # Task 9 (ADR 0015): the personal space has no folder; its notes live in each repo.
    home_dir, calls = home
    code, out = _run(tmp_path, capsys, "new", "personal")
    assert code == 0 and out["kind"] == "personal" and out["root"] is None
    assert ".project-memory" in out["notes"][0]
    assert not (home_dir / "Work/Personal").exists() and calls == []
    assert "direnv" not in out


def test_installer_is_found_in_the_checkout(monkeypatch):
    monkeypatch.delenv(spaces.INSTALLER_ENV, raising=False)
    found = spaces._installer()
    assert found is not None and found.name == "install-environment.py"
    monkeypatch.setenv(spaces.INSTALLER_ENV, "/nonexistent/install.py")
    assert spaces._installer() is None


@pytest.mark.parametrize(
    "name", ["a*b", "a[b]", "a{b}", "a\nb", "a\\b", " pad", "pad ", "#x", "!x"]
)
def test_unsafe_folder_names_are_refused_before_anything_is_created(home, tmp_path, capsys, name):
    home_dir, calls = home
    code, _err = _run(tmp_path, capsys, "new", "acme", "--name", name)
    assert code == 1 and calls == []
    assert not (home_dir / "Work").exists() or not list((home_dir / "Work").iterdir())


def test_company_folder_cannot_take_the_personal_folder_name(home, tmp_path, capsys):
    assert _run(tmp_path, capsys, "new", "acme", "--name", "personal")[0] == 1
    assert _run(tmp_path, capsys, "new", "acme", "--name", "Personal")[0] == 1


def test_existing_content_without_a_marker_is_refused_and_left_alone(home, tmp_path, capsys):
    home_dir, calls = home
    folder = home_dir / "Work/Acme"
    folder.mkdir(parents=True)
    (folder / "keep.txt").write_text("mine")
    code, err = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 1 and "not empty" in err and calls == []
    assert (folder / "keep.txt").read_text() == "mine"
    assert not (folder / space_layout.MARKER).exists()


def test_an_empty_existing_folder_is_adopted(home, tmp_path, capsys):
    home_dir, _calls = home
    (home_dir / "Work/Acme").mkdir(parents=True)
    code, _out = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 0 and (home_dir / "Work/Acme" / space_layout.MARKER).is_file()


def test_existing_space_is_reported_and_its_marker_is_not_rewritten(home, tmp_path, capsys):
    home_dir, _calls = home
    assert _run(tmp_path, capsys, "new", "acme", "--name", "Acme")[0] == 0
    marker = home_dir / "Work/Acme" / space_layout.MARKER
    marker.write_text(marker.read_text() + "# user note\n")
    before = marker.read_text()
    code, out = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 0 and out["existing"] is True
    assert marker.read_text() == before


def test_a_space_inside_another_space_is_refused(home, tmp_path, capsys, monkeypatch):
    home_dir, _calls = home
    assert _run(tmp_path, capsys, "new", "acme", "--name", "Acme")[0] == 0
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(home_dir / "Work/Acme/sub"))
    code, err = _run(tmp_path, capsys, "new", "inner")
    assert code == 1 and "inside" in err
    assert not (home_dir / "Work/Acme/sub").exists()


def test_installer_failure_exits_non_zero_and_keeps_the_folder(home, tmp_path, capsys, monkeypatch):
    home_dir, _calls = home
    monkeypatch.setattr(spaces, "_generate_settings", lambda: "failed: boom")
    code, err = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 1 and "boom" in err and str(home_dir / "Work/Acme") in err
    assert (home_dir / "Work/Acme" / space_layout.MARKER).is_file()


def test_installer_messages_are_passed_through(home, tmp_path, capsys, monkeypatch):
    status = spaces.SettingsStatus("generated", ["codex: reads stay possible"])
    monkeypatch.setattr(spaces, "_generate_settings", lambda: status)
    code, out = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 0 and out["settings"] == "generated"
    assert out["notes"] == ["codex: reads stay possible"]


def test_symlink_into_another_space_is_refused_and_leaves_nothing(home, tmp_path, capsys):
    home_dir, _calls = home
    assert _run(tmp_path, capsys, "new", "acme", "--name", "Acme")[0] == 0
    (home_dir / "Work/Acme/sub").mkdir()
    (home_dir / "Work/Sneaky").symlink_to(home_dir / "Work/Acme/sub")
    code, err = _run(tmp_path, capsys, "new", "sneaky")
    assert code == 1 and "inside" in err
    assert sorted(p.name for p in (home_dir / "Work/Acme/sub").iterdir()) == []


def test_symlink_to_an_empty_folder_elsewhere_is_accepted(home, tmp_path, capsys):
    home_dir, _calls = home
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (home_dir / "Work").mkdir()
    (home_dir / "Work/Linked").symlink_to(elsewhere)
    code, _out = _run(tmp_path, capsys, "new", "linked", "--name", "Linked")
    assert code == 0 and (elsewhere / space_layout.MARKER).is_file()
    ids = [e["id"] for e in space_layout.scan(home_dir / "Work")]
    assert "linked" in ids


def test_symlinked_work_root_works(home, tmp_path, capsys, monkeypatch):
    real = tmp_path / "real-work"
    real.mkdir()
    link = tmp_path / "link-work"
    link.symlink_to(real)
    monkeypatch.setenv(space_layout.WORK_ROOT_ENV, str(link))
    code, _out = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 0 and (real / "Acme" / space_layout.MARKER).is_file()


def test_survey_verdict_backstops_and_undoes_only_what_was_created(
    home, tmp_path, capsys, monkeypatch
):
    home_dir, calls = home
    monkeypatch.setattr(spaces, "_confirm_legitimate", lambda root, space_id: False)
    code, err = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 1 and "not be a valid space" in err and calls == []
    assert not (home_dir / "Work/Acme").exists()


def test_dangling_symlink_gets_a_clear_message(home, tmp_path, capsys):
    home_dir, _calls = home
    (home_dir / "Work").mkdir()
    (home_dir / "Work/Acme").symlink_to(tmp_path / "missing")
    code, err = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 1 and "missing folder" in err and "FileExistsError" not in err


def test_personal_name_is_validated_like_company_names(home, tmp_path, capsys):
    assert _run(tmp_path, capsys, "new", "personal", "--name", "../x")[0] == 1
    assert _run(tmp_path, capsys, "new", "personal", "--name", ".hidden")[0] == 1


def test_same_folder_other_case_is_the_existing_space(home, tmp_path, capsys):
    home_dir, _calls = home
    assert _run(tmp_path, capsys, "new", "acme", "--name", "Acme")[0] == 0
    if not (home_dir / "Work/acme").exists():
        pytest.skip("case-sensitive filesystem")
    code, out = _run(tmp_path, capsys, "new", "acme", "--name", "acme")
    assert code == 0 and out["existing"] is True


def test_missing_installer_is_loud(home, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(spaces, "_generate_settings", _REAL_GENERATE)
    monkeypatch.setenv(spaces.INSTALLER_ENV, str(tmp_path / "nope.py"))
    monkeypatch.setattr(spaces, "_installer", lambda: None)
    code, out = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 0 and out["settings"].startswith("pending")
    assert "No walls" in out["notes"][0] and "--spaces-only" in out["notes"][0]


def _stub(tmp_path, monkeypatch, body):
    script = tmp_path / "stub-installer.py"
    script.write_text(body)
    monkeypatch.setattr(spaces, "_generate_settings", _REAL_GENERATE)
    monkeypatch.setenv(spaces.INSTALLER_ENV, str(script))


def test_real_installer_stub_success_passes_stdout_and_stderr(home, tmp_path, capsys, monkeypatch):
    _stub(
        tmp_path,
        monkeypatch,
        "import sys\nprint('out one')\nprint('out two')\nprint('warn one', file=sys.stderr)\n"
        "print('args', *sys.argv[1:2])\n",
    )
    code, out = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 0 and out["settings"] == "generated"
    assert out["notes"] == ["out one", "out two", "args --spaces-only", "warn one"]


def test_real_installer_stub_failure_reports_all_stderr(home, tmp_path, capsys, monkeypatch):
    home_dir, _calls = home
    _stub(
        tmp_path,
        monkeypatch,
        "import sys\nprint('partial')\nprint('bad one', file=sys.stderr)\n"
        "print('bad two', file=sys.stderr)\nsys.exit(3)\n",
    )
    code, err = _run(tmp_path, capsys, "new", "acme", "--name", "Acme")
    assert code == 1 and "bad one; bad two" in err and "partial" in err
    assert (home_dir / "Work/Acme" / space_layout.MARKER).is_file()
