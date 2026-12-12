import json
import random
import subprocess
import time
from pathlib import Path

import pytest

from project_context import storage, verify_gate
from project_context.engine import Engine


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n")
    (root / "tests" / "test_app.py").write_text(
        "from src.app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n"
        "    assert add(0, 0) == 0\n"
    )
    git(root, "init", "-q")
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "add", ".")
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "commit", "-qm", "init")
    engine = Engine(tmp_path / "registry")
    project = engine.register(root)["project_id"]
    return engine, project, root


def begin(engine, project, root, turn="t1"):
    verify_gate.begin_turn(engine, project, "claude-code", "s", turn, str(root))


def stop(engine, project, message=""):
    payload = {"last_assistant_message": message, "stop_hook_active": False}
    return verify_gate.check_stop(engine, project, "claude-code", "s", payload)


def test_no_source_change_never_blocks(repo):
    engine, project, root = repo
    begin(engine, project, root)
    (root / "README.md").write_text("docs only")
    assert stop(engine, project) == {}


def test_passing_check_allows_and_writes_proof(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("def add(a, b):\n    return b + a\n")
    out = stop(engine, project)
    assert "decision" not in out and "Verified" in out["systemMessage"]
    proofs = list((root / ".project-memory" / "proofs").glob("*.md"))
    assert len(proofs) == 1 and "exit code: 0" in proofs[0].read_text()


def test_failing_check_blocks_three_times_then_allows(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "false", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("broken = True\n")
    for _ in range(3):
        out = stop(engine, project)
        assert out["decision"] == "block" and "exited 1" in out["reason"]
    out = stop(engine, project)
    assert "decision" not in out and "Not verified" in out["systemMessage"]


def test_blocked_line_allows(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "false", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("broken = True\n")
    out = stop(engine, project, "Done partly.\nBLOCKED: the API sandbox is down")
    assert "decision" not in out and "BLOCKED" in out["systemMessage"]


def test_weakened_tests_block_unless_explained(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    (root / "tests" / "test_app.py").write_text(
        "import pytest\nfrom src.app import add\n\n\n@pytest.mark.skip\ndef test_add():\n"
        "    assert add(1, 2) == 3\n"
    )
    out = stop(engine, project)
    assert out["decision"] == "block"
    assert "fewer assertions" in out["reason"] and "skip" in out["reason"]
    explained = "TEST-CHANGE: flaky on CI\nTEST-CHANGE: duplicate assertion"
    assert "decision" not in stop(engine, project, explained)


_APP_TEST = "tests/test_app.py"
_RENAMED_TEST = "tests/test_renamed.py"


def _rename_test(root, staged, new_text=None, extra=""):
    if staged:
        git(root, "mv", _APP_TEST, _RENAMED_TEST)
    else:
        (root / _APP_TEST).rename(root / _RENAMED_TEST)
    if new_text is not None:
        (root / _RENAMED_TEST).write_text(new_text)
    elif extra:
        with (root / _RENAMED_TEST).open("a") as handle:
            handle.write(extra)


@pytest.mark.parametrize("staged", [True, False])
@pytest.mark.parametrize("extra", ["", "\n\ndef test_more():\n    assert add(2, 2) == 4\n"])
def test_a_test_rename_without_weakening_does_not_block(repo, staged, extra):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    _rename_test(root, staged, extra=extra)
    out = stop(engine, project)
    assert "decision" not in out and "Verified" in out["systemMessage"]


@pytest.mark.parametrize("staged", [True, False])
def test_a_test_rename_that_drops_a_test_still_blocks(repo, staged):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    _rename_test(
        root,
        staged,
        new_text="from src.app import add\n\n\nassert add(1, 2) == 3\nassert add(0, 0) == 0\n",
    )
    out = stop(engine, project)
    assert out["decision"] == "block"
    assert f"{_APP_TEST} -> {_RENAMED_TEST}: fewer test cases" in out["reason"]


def test_a_test_renamed_out_of_the_test_suite_counts_as_deleted(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    git(root, "mv", _APP_TEST, "src/app_checks.py")
    out = stop(engine, project)
    assert out["decision"] == "block"
    assert f"{_APP_TEST}: test file deleted" in out["reason"]


@pytest.mark.parametrize("staged", [True, False])
def test_a_deleted_test_file_still_blocks(repo, staged):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    if staged:
        git(root, "rm", "-q", _APP_TEST)
    else:
        (root / _APP_TEST).unlink()
    (root / "tests").mkdir(exist_ok=True)  # git rm removes the emptied folder
    (root / "tests" / "test_other.py").write_text("def test_other():\n    assert True\n")
    out = stop(engine, project)
    assert out["decision"] == "block"
    assert f"{_APP_TEST}: test file deleted" in out["reason"]


def _test_body(seed, size):
    """A test file of about `size` characters with unique lines (like the reviewer's probe)."""
    rng = random.Random(seed)
    parts, index, total = [], 0, 0
    while total < size:
        part = (
            f"def test_{seed}_{index}():\n"
            f"    assert f({rng.randint(0, 10**6)}) == {rng.randint(0, 10**6)}\n\n"
        )
        parts.append(part)
        total += len(part)
        index += 1
    return "".join(parts)


def _large_unstaged_move(tmp_path, files=4, size=50_000):
    root = tmp_path / "big"
    (root / "tests" / "unit").mkdir(parents=True)
    for k in range(files):
        (root / "tests" / "unit" / f"test_m{k}.py").write_text(_test_body(k, size))
    git(root, "init", "-q")
    _commit(root, ".")
    base = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    (root / "tests" / "legacy").mkdir()
    for k in range(files):
        (root / "tests" / "unit" / f"test_m{k}.py").rename(
            root / "tests" / "legacy" / f"test_m{k}.py"
        )
    changed = verify_gate.changed_paths(root, {"base": base, "untracked": {}})
    return root, base, [p for p in changed if verify_gate._is_test(p)]


def test_a_large_unstaged_test_move_is_judged_quickly(tmp_path):
    root, base, tests = _large_unstaged_move(tmp_path)
    started = time.monotonic()
    findings = verify_gate._weakening(root, base, tests)
    assert time.monotonic() - started < 5
    # Paired as pure moves; under heavy load the budget may stop pairing, which is visible.
    assert all("rename pairing stopped early" in item for item in findings)


def test_spent_pairing_budget_reports_moved_tests_as_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(verify_gate, "_PAIRING_BUDGET", 0)
    root, base, tests = _large_unstaged_move(tmp_path, files=2, size=2_000)
    calls = []
    monkeypatch.setattr(
        verify_gate.difflib, "SequenceMatcher", lambda *a, **k: calls.append(a) or pytest.fail()
    )
    findings = verify_gate._weakening(root, base, tests)
    assert calls == []
    assert sorted(findings) == [
        f"tests/unit/test_m{k}.py: test file deleted (rename pairing stopped early)"
        for k in range(2)
    ]


def test_spent_pairing_budget_shows_in_the_block_reason(repo, monkeypatch):
    engine, project, root = repo
    monkeypatch.setattr(verify_gate, "_PAIRING_BUDGET", 0)
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    _rename_test(root, staged=False)
    out = stop(engine, project)
    assert out["decision"] == "block"
    assert "test file deleted (rename pairing stopped early)" in out["reason"]


def test_name_status_pairs_renames_from_nul_fields(repo):
    engine, project, root = repo
    begin(engine, project, root)
    git(root, "mv", _APP_TEST, _RENAMED_TEST)
    (root / "src" / "app.py").write_text("x = 1\n")
    snap = verify_gate.turn_snapshot(engine, project, "claude-code", "s")
    statuses, renames = verify_gate._name_status(root, snap["base"])
    assert renames == {_RENAMED_TEST: _APP_TEST}
    assert statuses["src/app.py"] == "M"


def test_timeout_is_not_verified_and_not_a_block(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "sleep 5", 1, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 1\n")
    out = stop(engine, project)
    assert "decision" not in out and "timed out" in out["systemMessage"]


def test_unchanged_tree_after_pass_is_not_rerun(repo, monkeypatch):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 1\n")
    stop(engine, project)
    calls = []
    monkeypatch.setattr(verify_gate, "_run", lambda *a, **k: calls.append(a))
    assert stop(engine, project) == {}
    assert calls == []


def _counted_runs(monkeypatch):
    calls = []

    def run(*args, **_kwargs):
        calls.append(args)
        return 0, "", 0.0

    monkeypatch.setattr(verify_gate, "_run", run)
    return calls


def test_doc_only_changes_after_a_pass_do_not_rerun(repo, monkeypatch):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 1\n")
    calls = _counted_runs(monkeypatch)
    assert "Verified" in stop(engine, project)["systemMessage"]
    (root / "CHANGELOG.md").write_text("## [Unreleased]\n- [Gate] x\n")
    (root / "docs").mkdir()
    (root / "docs" / "guide.rst").write_text("guide\n")
    (root / "README.md").write_text("readme\n")
    (root / ".project-memory" / "resume").mkdir(parents=True)
    (root / ".project-memory" / "resume" / "main.md").write_text("## Goal\nx\n")
    assert stop(engine, project) == {}
    assert len(calls) == 1


@pytest.mark.parametrize("change", ["edit", "new file", "delete", "chmod"])
def test_any_source_change_after_a_pass_reruns(repo, monkeypatch, change):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 1\n")
    calls = _counted_runs(monkeypatch)
    stop(engine, project)
    (root / "README.md").write_text("readme\n")
    if change == "edit":
        (root / "src" / "app.py").write_text("x = 2\n")
    elif change == "new file":
        (root / "src" / "extra.py").write_text("y = 1\n")
    elif change == "delete":
        (root / "tests" / "test_app.py").unlink()
    else:
        (root / "src" / "app.py").chmod(0o755)
    out = stop(engine, project)
    assert len(calls) == 2
    assert "decision" in out or "Verified" in out["systemMessage"]


def _passed_then(engine, project, root, monkeypatch, before=None, after=None):
    """In one turn: `before` and a source edit, a pass, `after`, then Stop again.

    Returns (check runs, second verdict); `before` changes are in the passing state.
    """
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    if before:
        before(root)
    (root / "src" / "app.py").write_text("x = 1\n")
    calls = _counted_runs(monkeypatch)
    assert "Verified" in stop(engine, project)["systemMessage"]
    if after:
        after(root)
    out = stop(engine, project)
    return len(calls), out


def _commit(root, *paths):
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "add", *paths)
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "commit", "-qm", "c")


@pytest.mark.parametrize(
    "path, text",
    [
        ("pyproject.toml", "broken = [\n"),
        ("package.json", '{"scripts": {"test": "false"}}\n'),
        (".github/workflows/x.yml", "on: push\n"),
        ("docs/conf.py", "x = 1\n"),
        ("setup.cfg", "[x]\n"),
        ("requirements.txt", "requests==1\n"),
        ("requirements-dev.txt", "pytest==1\n"),
        ("CMakeLists.txt", "project(x)\n"),
        ("tests/fixtures/expected.md", "# expected\n"),
    ],
)
def test_config_change_after_a_pass_reruns(repo, monkeypatch, path, text):
    engine, project, root = repo

    def change(root):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)

    runs, _ = _passed_then(engine, project, root, monkeypatch, after=change)
    assert runs == 2


@pytest.mark.parametrize("path", ["CHANGELOG.md", "README.md", "docs/guide.rst", "sub/CHANGES.md"])
def test_prose_change_after_a_pass_does_not_rerun(repo, monkeypatch, path):
    engine, project, root = repo

    def change(root):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("words\n")

    runs, out = _passed_then(engine, project, root, monkeypatch, after=change)
    assert (runs, out) == (1, {})


@pytest.mark.parametrize(
    "path, prose",
    [
        ("CHANGELOG.md", True),
        ("changelog", True),
        ("sub/CHANGELOG.rst", True),
        ("README.md", True),
        ("docs/a.RST", True),
        ("notes.txt", False),
        ("requirements.txt", False),
        ("CMakeLists.txt", False),
        ("tests/fixtures/expected.md", False),
        ("Tests/golden.md", False),
        ("pkg/testdata/out.rst", False),
        ("ui/__snapshots__/x.md", False),
        ("__tests__/x.md", False),
        ("ui/Snapshots/x.md", False),
        ("Golden/x.MD", False),
        ("tests/CHANGELOG.md", True),
        ("spec/x.md", False),
        ("api/Expected/out.md", False),
        ("test-data/x.md", False),
        ("test_data/x.rst", False),
        ("__test-data__/x.md", False),
        ("pkg/TEST-DATA/x.md", False),
        ("specs-guide/x.md", True),
        ("pyproject.toml", False),
        ("package.json", False),
        (".github/workflows/x.yml", False),
        ("docs/conf.py", False),
        ("LICENSE", False),
        ("src/app.py", False),
    ],
)
def test_is_prose(path, prose):
    assert verify_gate.is_prose(path) is prose


def test_staged_rename_to_a_doc_after_a_pass_reruns(repo, monkeypatch):
    engine, project, root = repo
    (root / "src" / "util.py").write_text("y = 1\n")
    _commit(root, "src/util.py")
    runs, _ = _passed_then(
        engine,
        project,
        root,
        monkeypatch,
        after=lambda r: git(r, "mv", "src/util.py", "src/util.md"),
    )
    assert runs == 2


def test_changed_paths_lists_both_sides_of_a_staged_rename(repo):
    engine, project, root = repo
    begin(engine, project, root)
    git(root, "mv", "src/app.py", "src/moved.py")
    snap = verify_gate.turn_snapshot(engine, project, "claude-code", "s")
    assert verify_gate.changed_paths(root, snap) == ["src/app.py", "src/moved.py"]


def test_symlink_target_change_after_a_pass_reruns(repo, monkeypatch):
    engine, project, root = repo
    target = root.parent / "outside.py"  # outside the repository: never a changed path itself
    target.write_text("t = 1\n")

    def link(root):
        (root / "src" / "link.py").symlink_to(target)

    def retarget(root):
        target.write_text("t = 22\n")

    runs, _ = _passed_then(engine, project, root, monkeypatch, before=link, after=retarget)
    assert runs == 2


def test_unreadable_file_change_after_a_pass_reruns(repo, monkeypatch):
    engine, project, root = repo
    secret = root / "src" / "locked.py"

    def lock(root):
        secret.write_text("a = 1\n")
        secret.chmod(0)

    def rewrite(root):
        secret.chmod(0o600)
        secret.write_text("a = 22222\n")
        secret.chmod(0)

    try:
        runs, _ = _passed_then(engine, project, root, monkeypatch, before=lock, after=rewrite)
    finally:
        secret.chmod(0o600)
    assert runs == 2


def test_submodule_commit_after_a_pass_reruns(repo, monkeypatch):
    engine, project, root = repo
    sub = root / "sub"

    def commit_in_sub(value):
        (sub / "m.py").write_text(f"m = {value}\n")
        _commit(sub, "m.py")

    def add_sub(root):
        sub.mkdir()
        git(sub, "init", "-q")
        commit_in_sub(1)
        _commit(root, "sub")
        commit_in_sub(2)  # the gitlink is changed this turn, before the pass

    runs, _ = _passed_then(
        engine, project, root, monkeypatch, before=add_sub, after=lambda r: commit_in_sub(3)
    )
    assert runs == 2


def test_block_reason_starts_with_the_verify_continuation(repo):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "false", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 1\n")
    out = stop(engine, project)
    assert out["reason"].startswith(verify_gate.VERIFY_CONTINUATION)
    assert "Verification failed before finishing" in out["reason"]


def test_supplied_changed_paths_are_used(repo, monkeypatch):
    engine, project, root = repo
    verify_gate.command_config(engine, project, "true", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 1\n")
    monkeypatch.setattr(verify_gate, "changed_paths", lambda *a, **k: pytest.fail("recomputed"))
    payload = {"last_assistant_message": ""}
    assert verify_gate.check_stop(engine, project, "claude-code", "s", payload, changed=[]) == {}


def test_no_command_reminds_once(repo):
    engine, project, root = repo
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 1\n")
    first = stop(engine, project)
    assert "verify-command" in first["systemMessage"]
    begin(engine, project, root, "t2")
    (root / "src" / "app.py").write_text("x = 2\n")
    assert stop(engine, project) == {}


def test_non_git_folder_is_ignored(tmp_path):
    engine = Engine(tmp_path / "registry")
    folder = tmp_path / "plain"
    folder.mkdir()
    project = engine.register(folder)["project_id"]
    verify_gate.begin_turn(engine, project, "codex", "s", "t", str(folder))
    payload = {"last_assistant_message": ""}
    assert verify_gate.check_stop(engine, project, "codex", "s", payload) == {}


@pytest.mark.parametrize(
    "files, expected",
    [
        ({"package.json": json.dumps({"scripts": {"test": "vitest run"}})}, "npm test"),
        (
            {"package.json": json.dumps({"scripts": {"test": "jest"}}), "pnpm-lock.yaml": ""},
            "pnpm test",
        ),
        ({"pyproject.toml": "[tool.pytest.ini_options]\n", "uv.lock": ""}, "uv run pytest -q"),
        ({"pytest.ini": "[pytest]\n"}, "python3 -m pytest -q"),
        ({"Makefile": "test:\n\techo ok\n"}, "make test"),
        ({"Cargo.toml": "[package]\n"}, "cargo test"),
        ({"go.mod": "module x\n"}, "go test ./..."),
        (
            {"package.json": json.dumps({"scripts": {"test": 'echo "Error: no test specified"'}})},
            None,
        ),
        ({}, None),
    ],
)
def test_detect_command(tmp_path, files, expected):
    for name, text in files.items():
        Path(tmp_path, name).write_text(text)
    assert verify_gate.detect_command(tmp_path) == expected


def test_cli_verify_command_round_trip(repo, capsys):
    from project_context import cli

    engine, project, _root = repo
    registry = ["--registry", str(engine.registry_dir)]
    assert cli.main(registry + ["verify-command", project, "make check", "--timeout", "90"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "command": "make check",
        "timeout": 90,
        "source": "configured",
    }
    assert cli.main(registry + ["verify-command", project, "--clear"]) == 0
    assert json.loads(capsys.readouterr().out)["source"] == "detected"


def test_check_runs_in_project_root_inside_git_toplevel(tmp_path, monkeypatch):
    top = tmp_path / "mono"
    pkg = top / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "app.py").write_text("x = 0\n")
    git(top, "init", "-q")
    git(top, "-c", "user.email=t@e.st", "-c", "user.name=t", "add", ".")
    git(top, "-c", "user.email=t@e.st", "-c", "user.name=t", "commit", "-qm", "init")
    engine = Engine(tmp_path / "registry")
    project = engine.register(top)["project_id"]
    # register() normalises to the git root; a stored subdirectory root must still be honoured.
    monkeypatch.setattr(engine, "connect", lambda _project: storage.connect(top))
    monkeypatch.setattr(engine, "project_root", lambda _project: pkg)
    verify_gate.command_config(engine, project, "pwd > ran_here.txt", None, False)
    verify_gate.begin_turn(engine, project, "claude-code", "s", "t", str(pkg))
    (pkg / "app.py").write_text("x = 1\n")
    out = verify_gate.check_stop(engine, project, "claude-code", "s", {})
    assert "Verified" in out["systemMessage"]
    assert (pkg / "ran_here.txt").exists() and not (top / "ran_here.txt").exists()


def test_session_outside_project_skips_with_message(tmp_path):
    top = tmp_path / "other"
    top.mkdir()
    (top / "a.py").write_text("x = 0\n")
    git(top, "init", "-q")
    git(top, "-c", "user.email=t@e.st", "-c", "user.name=t", "add", ".")
    git(top, "-c", "user.email=t@e.st", "-c", "user.name=t", "commit", "-qm", "init")
    engine = Engine(tmp_path / "registry")
    folder = tmp_path / "proj"
    folder.mkdir()
    project = engine.register(folder)["project_id"]
    verify_gate.command_config(engine, project, "touch ran.txt", None, False)
    verify_gate.begin_turn(engine, project, "claude-code", "s", "t", str(top))
    (top / "a.py").write_text("x = 1\n")
    out = verify_gate.check_stop(engine, project, "claude-code", "s", {})
    assert "decision" not in out and "outside the project" in out["systemMessage"]
    assert not (top / "ran.txt").exists() and not (folder / "ran.txt").exists()


SECRET = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def test_command_secret_is_redacted_everywhere_but_still_runs(repo, capsys):
    from project_context import cli

    engine, project, root = repo
    command = f"API_TOKEN={SECRET} sh -c 'exit 1'"
    registry = ["--registry", str(engine.registry_dir)]
    assert cli.main(registry + ["verify-command", project, command]) == 0
    assert SECRET not in capsys.readouterr().out
    assert SECRET in verify_gate.command_config(engine, project, None, None, False)["command"]
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("broken = True\n")
    out = stop(engine, project)
    assert out["decision"] == "block" and "exited 1" in out["reason"]
    assert SECRET not in json.dumps(out)
    proof = next((root / ".project-memory" / "proofs").glob("*.md")).read_text()
    assert SECRET not in proof


@pytest.mark.parametrize("nested", [False, True])
def test_linked_worktree_session_runs_check_in_worktree(tmp_path, nested):
    main = tmp_path / "main"
    main.mkdir()
    (main / "a.py").write_text("x = 0\n")
    git(main, "init", "-q")
    git(main, "-c", "user.email=t@e.st", "-c", "user.name=t", "add", ".")
    git(main, "-c", "user.email=t@e.st", "-c", "user.name=t", "commit", "-qm", "init")
    tree = (main / ".claude" / "worktrees" / "w") if nested else tmp_path / "w"
    git(main, "worktree", "add", "-q", "-b", "wt", str(tree))
    engine = Engine(tmp_path / "registry")
    project = engine.register(tree)["project_id"]
    assert engine.project_root(project) == main.resolve()
    verify_gate.command_config(engine, project, "touch ran_here.txt", None, False)
    verify_gate.begin_turn(engine, project, "claude-code", "s", "t", str(tree))
    (tree / "a.py").write_text("x = 1\n")
    out = verify_gate.check_stop(engine, project, "claude-code", "s", {})
    assert "Verified" in out["systemMessage"]
    assert (tree / "ran_here.txt").exists() and not (main / "ran_here.txt").exists()


def test_check_output_secret_is_redacted(repo):
    engine, project, root = repo
    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    (root / "emit.sh").write_text(f'printf "token {secret}\\n"; exit 1\n')
    verify_gate.command_config(engine, project, "sh emit.sh", None, False)
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("broken = True\n")
    out = stop(engine, project)
    assert SECRET not in json.dumps(out) and secret not in json.dumps(out)
    proof = next((root / ".project-memory" / "proofs").glob("*.md")).read_text()
    assert secret not in proof and "REDACTED" in proof


def test_shared_git_toplevel_helper(repo, tmp_path):
    from project_context import git_tools

    _engine, _project, root = repo
    assert git_tools.toplevel(root / "src") == root.resolve()
    plain = tmp_path / "plain-folder"
    plain.mkdir()
    assert git_tools.toplevel(plain) is None
    assert git_tools.toplevel(tmp_path / "missing") is None


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_stored_timeout_is_capped_at_the_stop_budget_for_every_client(repo, monkeypatch, client):
    engine, project, root = repo
    with engine.connect(project) as db:
        db.execute(
            "INSERT INTO metadata(key,value) VALUES('verify_command',?)",
            (json.dumps({"command": "true", "timeout": 900}),),
        )
    seen = []
    monkeypatch.setattr(
        verify_gate, "_run", lambda command, root, timeout: seen.append(timeout) or (0, "", 0.0)
    )
    verify_gate.begin_turn(engine, project, client, "s", "t", str(root))
    (root / "src" / "app.py").write_text("x = 1\n")
    verify_gate.check_stop(engine, project, client, "s", {})
    assert seen == [verify_gate.STOP_BUDGET_SECONDS] and verify_gate.STOP_BUDGET_SECONDS == 300


def test_timeout_above_the_stop_budget_is_rejected(repo, capsys):
    from project_context import cli

    engine, project, _root = repo
    with pytest.raises(ValueError, match="300"):
        verify_gate.command_config(engine, project, "make check", 301, False)
    registry = ["--registry", str(engine.registry_dir)]
    assert cli.main(registry + ["verify-command", project, "make check", "--timeout", "900"]) == 1
    assert "300" in capsys.readouterr().err
    assert verify_gate.command_config(engine, project, "make check", 300, False)["timeout"] == 300


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_blank_command_is_rejected(repo, blank):
    engine, project, _root = repo
    with pytest.raises(ValueError, match="blank"):
        verify_gate.command_config(engine, project, blank, None, False)
    assert verify_gate.command_config(engine, project, None, None, False)["source"] == "detected"


def test_timeout_kills_the_whole_process_tree_and_decodes_output(tmp_path):
    import os
    import time

    pid_file = tmp_path / "child.pid"
    command = f"sleep 30 & echo $! > {pid_file}; echo started-line; echo second-line; wait"
    code, output, _duration = verify_gate._run(command, tmp_path, 1)
    assert code is None
    assert "started-line\nsecond-line" in output and not output.startswith("b'")
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    alive = True
    while alive and time.monotonic() < deadline:
        try:
            os.kill(child, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            alive = False
    assert not alive, "the check's child process outlived the timeout"


def test_state_helpers_round_trip(repo):
    engine, project, _ = repo
    with engine.connect(project) as db:
        assert storage.load_state(db, "k") is None
        storage.save_state(db, "k", {"a": 1}, "test")
        assert storage.load_state(db, "k") == {"a": 1}
        storage.save_state(db, "k", None, "test")
        assert storage.load_state(db, "k") is None


def test_save_state_updates_status_and_load_can_be_tolerant(repo):
    engine, project, _ = repo
    with engine.connect(project) as db:
        storage.save_state(db, "k", {"a": 1}, "one")
        storage.save_state(db, "k", {"a": 2}, "two")
        assert (
            db.execute("SELECT status FROM sync_state WHERE source_id='k'").fetchone()[0] == "two"
        )
        db.execute("UPDATE sync_state SET cursor='not json' WHERE source_id='k'")
        assert storage.load_state(db, "k", tolerant=True) is None
        db.execute("UPDATE sync_state SET cursor='[1]' WHERE source_id='k'")
        assert storage.load_state(db, "k", tolerant=True) is None
        assert storage.load_state(db, "k") == [1]


def test_non_ascii_and_odd_paths_are_decoded(repo):
    engine, project, root = repo
    (root / "café.md").write_text("old")
    (root / "odd 'q' name.py").write_text("a = 1\n")
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "add", ".")
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "commit", "-qm", "odd")
    begin(engine, project, root)
    (root / "café.md").write_text("new")
    (root / "odd 'q' name.py").write_text("a = 2\n")
    (root / "café.py").write_text("b = 1\n")
    snap = verify_gate.turn_snapshot(engine, project, "claude-code", "s")
    assert verify_gate.changed_paths(root, snap) == [
        "café.md",
        "café.py",
        "odd 'q' name.py",
    ]
    assert verify_gate.is_doc("café.md")


def test_untracked_non_ascii_source_triggers_the_check(repo):
    engine, project, root = repo
    begin(engine, project, root)
    (root / "café.py").write_text("b = 1\n")
    snap = verify_gate.turn_snapshot(engine, project, "claude-code", "s")
    assert verify_gate.changed_paths(root, snap) == ["café.py"]
    assert "Verification skipped" not in str(stop(engine, project))


def test_memory_exclusion_is_anchored_to_the_project_root(repo):
    engine, project, root = repo
    begin(engine, project, root)
    nested = root / "src" / ".project-memory"
    nested.mkdir()
    (nested / "x.py").write_text("x = 1\n")
    snap = verify_gate.turn_snapshot(engine, project, "claude-code", "s")
    assert verify_gate.changed_paths(root, snap) == ["src/.project-memory/x.py"]


def test_passed_proof_handles_multiline_and_backtick_commands():
    multi = {"systemMessage": "Verified: `make a\nmake b` passed. Proof: /p/proof.md"}
    assert verify_gate.passed_proof(multi) == ("make a\nmake b", "/p/proof.md")
    tick = {"systemMessage": "Verified: `echo `x`` passed. Proof: /p/proof.md"}
    assert verify_gate.passed_proof(tick) == ("echo `x`", "/p/proof.md")


def test_turn_snapshot_records_head_and_is_a_copy(repo):
    engine, project, root = repo
    begin(engine, project, root)
    head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], check=False, capture_output=True, text=True
    ).stdout.strip()
    snap = verify_gate.turn_snapshot(engine, project, "claude-code", "s")
    assert snap["head"] == head and snap["turn"] == "t1"
    snap["blocks"] = 99
    assert verify_gate.turn_snapshot(engine, project, "claude-code", "s")["blocks"] == 0


def test_turn_snapshot_is_none_outside_git(tmp_path):
    engine = Engine(tmp_path / "registry")
    plain = tmp_path / "plain"
    plain.mkdir()
    project = engine.register(plain)["project_id"]
    verify_gate.begin_turn(engine, project, "claude-code", "s", "t1", str(plain))
    assert verify_gate.turn_snapshot(engine, project, "claude-code", "s") is None


def test_changed_paths_lists_edits_and_new_files_but_never_memory(repo):
    engine, project, root = repo
    begin(engine, project, root)
    (root / "src" / "app.py").write_text("x = 2\n")
    (root / "src" / "new.py").write_text("y = 1\n")
    memory = root / ".project-memory" / "resume"
    memory.mkdir(parents=True, exist_ok=True)
    (memory / "main.md").write_text("note")
    snap = verify_gate.turn_snapshot(engine, project, "claude-code", "s")
    assert verify_gate.changed_paths(root, snap) == ["src/app.py", "src/new.py"]


def test_changed_paths_handles_spaces_renames_and_deletions(repo):
    engine, project, root = repo
    (root / "src" / "gone.py").write_text("g = 1\n")
    (root / "src" / "old name.py").write_text("o = 1\n")
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "add", ".")
    git(root, "-c", "user.email=t@e.st", "-c", "user.name=t", "commit", "-qm", "more")
    begin(engine, project, root)
    (root / "src" / "gone.py").unlink()
    (root / "src" / "old name.py").rename(root / "src" / "new name.py")
    snap = verify_gate.turn_snapshot(engine, project, "claude-code", "s")
    assert verify_gate.changed_paths(root, snap) == [
        "src/gone.py",
        "src/new name.py",
        "src/old name.py",
    ]


def test_is_doc_is_public():
    assert verify_gate.is_doc("README.md")
    assert verify_gate.is_doc("docs/tool.py")
    assert verify_gate.is_doc("CHANGELOG.md")
    assert not verify_gate.is_doc("src/app.py")


@pytest.mark.parametrize(
    ("verdict", "label"),
    [
        ({"decision": "block", "reason": "x"}, "failed"),
        ({"systemMessage": "Verified: `true` passed. Proof: p"}, "passed"),
        ({"systemMessage": "Not verified: `x` timed out after 1s. Proof: p"}, "not_verified"),
        ({"systemMessage": "Verification skipped: the assistant reported BLOCKED."}, "skipped"),
        ({"systemMessage": "No check command found for this project."}, "no_command"),
        ({"systemMessage": "verification unavailable: RuntimeError"}, "unavailable"),
        ({}, None),
    ],
)
def test_result_label(verdict, label):
    assert verify_gate.result_label(verdict) == label


def test_passed_proof_reads_only_a_passing_verdict():
    verdict = {"systemMessage": "Verified: `make test` passed. Proof: /p/proof.md"}
    assert verify_gate.passed_proof(verdict) == ("make test", "/p/proof.md")
    timed_out = {"systemMessage": "Not verified: `x` timed out after 1s. Proof: p"}
    assert verify_gate.passed_proof(timed_out) is None
    assert verify_gate.passed_proof({"decision": "block", "reason": "x"}) is None
    assert verify_gate.passed_proof({"systemMessage": "Verified: `x` passed. Proof: None"}) is None
