import ast
import subprocess
import tomllib
from pathlib import Path

import pytest

from project_context import space_layout


def _spaces(root):
    return [
        {"id": "acme", "name": "Acme", "kind": "company", "root": str(root / "Acme")},
        {"id": "beta", "name": "Beta", "kind": "company", "root": str(root / "Beta")},
        {"id": "personal", "name": "Personal", "kind": "personal", "root": str(root / "Personal")},
    ]


def test_claude_wall_denies_every_other_space(tmp_path):
    listed = _spaces(tmp_path)
    wall = space_layout.claude_wall(listed[0], listed)
    assert wall["values"] == {
        "blockReadsOutsideWorkingDirectories": True,
        "blockWritesOutsideWorkingDirectories": True,
    }
    beta = "//" + str(tmp_path / "Beta").lstrip("/") + "/**"
    for tool in ("Read", "Edit", "Cd"):
        assert f"{tool}({beta})" in wall["deny"]
    assert any("Personal" in rule for rule in wall["deny"])
    assert not any("/Acme/" in rule for rule in wall["deny"])
    assert "sandbox" not in wall


def test_walled_folders_are_denied_in_both_outputs(tmp_path):
    listed = _spaces(tmp_path)
    stray = str(tmp_path / "Stray")
    home = tmp_path / "home"
    home.mkdir()
    assert stray in space_layout.other_roots(listed[0], listed, [stray])
    wall = space_layout.claude_wall(listed[0], listed, [stray])
    for tool in ("Read", "Edit", "Cd"):
        assert f"{tool}(//{stray.lstrip('/')}/**)" in wall["deny"]
    lines = space_layout.codex_profile(listed[0], listed, home, [stray])
    rules = tomllib.loads("\n".join(lines))["permissions"]["space-acme"]["filesystem"]
    assert rules[stray] == "deny"
    # the default (no walled argument) is unchanged
    plain = space_layout.codex_profile(listed[0], listed, home)
    assert stray not in tomllib.loads("\n".join(plain))["permissions"]["space-acme"]["filesystem"]


def test_codex_profile_is_valid_toml_with_the_expected_rules(tmp_path):
    listed = _spaces(tmp_path)
    home = tmp_path / "home"
    (home / ".cargo").mkdir(parents=True)
    lines = space_layout.codex_profile(listed[0], listed, home)
    assert lines[0] == "[permissions.space-acme]"
    rules = tomllib.loads("\n".join(lines))["permissions"]["space-acme"]["filesystem"]
    assert rules[":root"] == "deny" and rules[":minimal"] == "read"
    assert rules[":tmpdir"] == "write" and rules[":slash_tmp"] == "write"
    assert rules[str(tmp_path / "Acme")] == "write"
    assert rules[str(tmp_path / "Beta")] == "deny"
    assert rules[str(tmp_path / "Personal")] == "deny"
    assert rules[str(home / ".cargo")] == "read"
    assert str(home / ".npm") not in rules  # only paths that exist
    assert rules["/dev"] == "write"


def test_codex_profile_reads_shared_config_that_exists(tmp_path):
    listed = _spaces(tmp_path)
    home = tmp_path / "home"
    (home / ".codex" / "plugins").mkdir(parents=True)
    (home / ".codex" / "history.jsonl").write_text("x")
    lines = space_layout.codex_profile(listed[0], listed, home)
    rules = tomllib.loads("\n".join(lines))["permissions"]["space-acme"]["filesystem"]
    assert rules[str(home / ".codex" / "plugins")] == "read"
    assert str(home / ".codex" / "history.jsonl") not in rules


BAD_NAMES = ["a*b", "a?b", "a[b", "a]b", "a\\b", "a{b", "a}b", "!a", "#a", " a", "a ", "a\t"]
BAD_NAMES += ["a\nb", "a\rb", "a\tb", "a\x7fb", "a\x00b", "a\x1fb"]


@pytest.mark.parametrize("path", ["relative/Acme", "Acme", "", "/Work//Acme", "/Work/Acme/", "/"])
def test_relative_and_empty_component_paths_are_refused(tmp_path, path):
    bad = {"id": "bad", "name": "Bad", "kind": "company", "root": path}
    good = _spaces(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    with pytest.raises(ValueError):
        space_layout.claude_wall(good[0], good + [bad])
    with pytest.raises(ValueError):
        space_layout.codex_profile(good[0], good, home, [path])
    with pytest.raises(ValueError):
        space_layout.codex_selection(bad, False)


@pytest.mark.parametrize("name", BAD_NAMES)
def test_pattern_paths_are_refused_everywhere(tmp_path, name):
    bad = {"id": "bad", "name": "Bad", "kind": "company", "root": str(tmp_path / name)}
    good = _spaces(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    with pytest.raises(ValueError, match="deny rule"):
        space_layout.claude_wall(good[0], good + [bad])
    with pytest.raises(ValueError):
        space_layout.claude_wall(good[0], good, [bad["root"]])
    with pytest.raises(ValueError):
        space_layout.codex_profile(good[0], good + [bad], home)
    with pytest.raises(ValueError):
        space_layout.codex_profile(bad, good, home)
    with pytest.raises(ValueError):
        space_layout.codex_profile(good[0], good, home, [bad["root"]])
    for profiles in (True, False):
        with pytest.raises(ValueError):
            space_layout.codex_selection(bad, profiles)


def test_pattern_characters_in_the_home_are_refused(tmp_path):
    listed = _spaces(tmp_path)
    home = tmp_path / "ho*me"
    (home / ".cargo").mkdir(parents=True)
    with pytest.raises(ValueError):
        space_layout.codex_profile(listed[0], listed, home)


def test_paths_with_quotes_dollars_and_newlines_stay_valid(tmp_path):
    odd = {
        "id": "odd",
        "name": "Odd",
        "kind": "company",
        "root": str(tmp_path / 'A"b $c`d (e) fg'),
    }
    listed = _spaces(tmp_path) + [odd]
    home = tmp_path / "home"
    home.mkdir()
    wall = space_layout.claude_wall(listed[0], listed)
    assert "Read(//" + odd["root"].lstrip("/") + "/**)" in wall["deny"]
    own_wall = space_layout.claude_wall(odd, listed)
    assert not any('A"b' in rule for rule in own_wall["deny"])
    assert 'A"b' in space_layout.shell_alternative(odd, home)
    assert all('A"b' not in line for line in space_layout.envrc_lines(odd, home))
    lines = space_layout.codex_profile(listed[0], listed, home)
    rules = tomllib.loads("\n".join(lines))["permissions"]["space-acme"]["filesystem"]
    assert rules[odd["root"]] == "deny"
    own = space_layout.codex_profile(odd, listed, home)
    assert (
        tomllib.loads("\n".join(own))["permissions"]["space-odd"]["filesystem"][odd["root"]]
        == "write"
    )
    fallback = tomllib.loads("\n".join(space_layout.codex_selection(odd, False)))
    assert fallback["sandbox_workspace_write"]["writable_roots"] == [odd["root"]]


def test_codex_selection_and_fallback_parse(tmp_path):
    acme = _spaces(tmp_path)[0]
    profiles = tomllib.loads("\n".join(space_layout.codex_selection(acme, True)))
    assert profiles == {"default_permissions": "space-acme"}
    fallback = tomllib.loads("\n".join(space_layout.codex_selection(acme, False)))
    assert fallback["sandbox_mode"] == "workspace-write"
    assert fallback["sandbox_workspace_write"]["writable_roots"] == [str(tmp_path / "Acme")]


def test_envrc_points_both_clients_at_the_cabinet(tmp_path):
    acme = _spaces(tmp_path)[0]
    home = tmp_path / "home"
    lines = space_layout.envrc_lines(acme, home)
    assert lines == [
        f"export CLAUDE_CONFIG_DIR={home / '.claude-spaces/acme'}",
        f"export CODEX_HOME={home / '.codex-spaces/acme'}",
    ]
    assert space_layout.shell_alternative(acme, home).startswith(
        f"cd {tmp_path / 'Acme'} && export"
    )


# Review 9 (I1): a company's walls name every personal location, not only the legacy folder.


def _repos_folder(tmp_path):
    """A repos-folder work root: Acme and Beta companies beside personal repos and a file."""
    root = tmp_path / "GitHub"
    for folder, space_id in (("Acme", "acme"), ("Beta", "beta")):
        (root / folder).mkdir(parents=True)
        (root / folder / space_layout.MARKER).write_text(space_layout.marker_text(space_id, folder))
    for name in ("mine", "mine2"):
        (root / name / ".project-memory" / "people").mkdir(parents=True)
    (root / "notes.txt").write_text("personal\n")
    return root


def _registry(path, roots):
    import sqlite3

    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE projects(project_id TEXT PRIMARY KEY,root TEXT UNIQUE,name TEXT)")
        for index, root in enumerate(roots):
            db.execute("INSERT INTO projects VALUES(?,?,?)", (str(index), str(root), "p"))
    return path


def test_personal_locations_are_every_non_company_child_and_outside_personal_roots(tmp_path):
    root = _repos_folder(tmp_path)
    outside = tmp_path / "elsewhere" / "side"
    outside.mkdir(parents=True)
    registry = _registry(
        tmp_path / "registry.sqlite",
        [
            root / "Acme" / "web",  # company repo: never personal
            root / "mine",  # already covered by the work-root child
            outside,  # personal repo outside the work root
            tmp_path,  # an ancestor of the work root: never written (it would hold Acme)
            tmp_path / "gone",  # missing folder: left out
        ],
    )
    found = space_layout.wall_inputs(root, registry)
    assert found.personal == [
        str(root / "mine"),
        str(root / "mine2"),
        str(root / "notes.txt"),
        str(outside),
    ]
    assert found.unsafe == {}
    assert not (root / space_layout.PERSONAL_FOLDER).exists()


def test_company_walls_deny_personal_locations_and_drop_a_missing_personal_folder(tmp_path):
    root = _repos_folder(tmp_path)
    found = space_layout.wall_inputs(root, None)
    acme = next(space for space in found.spaces if space["id"] == "acme")
    deny = space_layout.claude_wall(acme, found.spaces, found.walled, found.personal)["deny"]
    for name in ("mine", "mine2"):
        for tool in ("Read", "Edit", "Cd"):
            assert f"{tool}(//{str(root / name).lstrip('/')}/**)" in deny
    # A file is denied by its exact path.
    assert f"Read(//{str(root / 'notes.txt').lstrip('/')})" in deny
    assert f"Read(//{str(root / 'Beta').lstrip('/')}/**)" in deny
    assert not any("/Personal" in rule for rule in deny)  # the folder does not exist
    assert not any("/Acme" in rule for rule in deny)
    home = tmp_path / "home"
    home.mkdir()
    lines = space_layout.codex_profile(acme, found.spaces, home, found.walled, found.personal)
    rules = tomllib.loads("\n".join(lines))["permissions"]["space-acme"]["filesystem"]
    assert rules[str(root / "mine")] == "deny" and rules[str(root / "notes.txt")] == "deny"
    assert str(root / space_layout.PERSONAL_FOLDER) not in rules
    # A Personal folder that does exist is a non-company child: still denied.
    (root / space_layout.PERSONAL_FOLDER).mkdir()
    found = space_layout.wall_inputs(root, None)
    deny = space_layout.claude_wall(acme, found.spaces, found.walled, found.personal)["deny"]
    assert f"Read(//{str(root / 'Personal').lstrip('/')}/**)" in deny


def _environment(root, home):
    """The shared environment repo in the work root, linked from home/.claude like the installer."""
    env = root / "ClaudeCode"
    for folder in ("home/rules", "home/skills", "scripts", "packages", ".project-memory", "reports"):
        (env / folder).mkdir(parents=True)
    (env / "README.md").write_text("x")
    (env / "CHANGELOG.md").write_text("x")
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "rules").symlink_to(env / "home" / "rules")
    return env


def test_shared_environment_is_readable_and_only_its_private_parts_are_walled(tmp_path):
    root = _repos_folder(tmp_path)
    home = tmp_path / "home"
    env = _environment(root, home)
    assert space_layout.environment_root(home) == str(env)
    found = space_layout.wall_inputs(root, None, home)
    assert str(env) not in found.personal
    for private in (".project-memory", "reports", "CHANGELOG.md"):
        assert str(env / private) in found.personal
    for shared in ("home", "scripts", "packages", "README.md"):
        assert str(env / shared) not in found.personal
    assert str(root / "mine") in found.personal  # other personal repos stay walled
    acme = next(space for space in found.spaces if space["id"] == "acme")
    deny = space_layout.claude_wall(acme, found.spaces, found.walled, found.personal)["deny"]
    assert f"Read(//{str(env / 'reports').lstrip('/')}/**)" in deny
    assert not any(rule.endswith(str(env).lstrip("/") + "/**)") for rule in deny)
    lines = space_layout.codex_profile(acme, found.spaces, home, found.walled, found.personal)
    rules = tomllib.loads("\n".join(lines))["permissions"]["space-acme"]["filesystem"]
    assert rules[str(env / "scripts")] == "read" and rules[str(env / "home")] == "read"
    assert rules[str(env / ".project-memory")] == "deny"
    assert str(env) not in rules


def test_no_environment_link_means_no_environment(tmp_path):
    home = tmp_path / "home"
    (home / ".claude" / "rules").mkdir(parents=True)  # a real folder, not a link
    assert space_layout.environment_root(home) is None
    assert space_layout.environment_read(home) == []


def test_unsafe_personal_names_are_left_out_with_a_reason(tmp_path):
    root = _repos_folder(tmp_path)
    (root / "old [copy]").mkdir()
    found = space_layout.wall_inputs(root, None)
    assert str(root / "old [copy]") in found.unsafe
    assert str(root / "old [copy]") not in found.personal


def test_layout_parses_as_python_39():
    ast.parse(Path(space_layout.__file__).read_text(), feature_version=(3, 9))


def test_layout_runs_on_the_system_python_39():
    python = Path("/usr/bin/python3")
    if not python.exists():
        pytest.skip("no system python3")
    loader = (
        "import importlib.util,sys;"
        "s=importlib.util.spec_from_file_location('l',sys.argv[1]);"
        "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
        "print(m.codex_profile_name('acme'))"
    )
    result = subprocess.run(
        [str(python), "-B", "-c", loader, space_layout.__file__],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "space-acme"
