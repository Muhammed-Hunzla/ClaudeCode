import subprocess
import sys
import types

import pytest

from project_context import git_tools, models
from project_context.hooks import _record_native_scope


def rev(root, *flags):
    return subprocess.run(
        ["git", "-C", str(root), "rev-parse", *flags, "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_branch_label_names_the_branch(git_project):
    _, root, _ = git_project
    assert git_tools.branch_name(root) == "main"
    assert git_tools.branch_label(root) == "main"
    assert git_tools.head_sha(root) == rev(root)
    assert git_tools.head_sha(root, short=True) == rev(root, "--short")


def test_branch_label_for_a_detached_head(git_project, git):
    _, root, _ = git_project
    git(root, "checkout", "-q", "--detach")
    assert git_tools.branch_name(root) is None
    assert git_tools.branch_label(root) == f"detached-{rev(root, '--short')}"


def test_branch_label_outside_git(tmp_path):
    assert git_tools.branch_label(tmp_path) == "no-git"
    assert git_tools.branch_label(None) == "no-git"
    assert git_tools.head_sha(tmp_path) is None
    assert git_tools.toplevel(tmp_path) is None


def test_unborn_branch_has_a_name_but_no_head(tmp_path, git):
    git(tmp_path, "init", "-q", "-b", "main")
    assert git_tools.head_sha(tmp_path) is None
    assert git_tools.branch_label(tmp_path) == "main"


def test_native_scope_records_the_full_sha_when_detached(git_project, git):
    engine, root, project = git_project
    git(root, "checkout", "-q", "--detach")
    _record_native_scope(engine, project, "codex", "s", str(root))
    assert engine.session_scope(project, "codex", "s") == {
        "branch": rev(root),
        "worktree": str(root),
    }


def test_load_module_prefers_a_stub(monkeypatch):
    stub = types.SimpleNamespace(answer=42)
    monkeypatch.setitem(sys.modules, "project_context.zz_stub", stub)
    assert models.load_module("zz_stub") is stub


def test_branch_label_known_repo_skips_the_toplevel_check(git_project, monkeypatch):
    _, root, _ = git_project

    def fail(*args, **kwargs):
        raise AssertionError("toplevel must not run")

    monkeypatch.setattr(git_tools, "toplevel", fail)
    assert git_tools.branch_label(root, known_repo=True) == "main"
    assert git_tools.branch_label(None, known_repo=True) == "no-git"


def test_checkout_dir_for_the_same_repository(git_project):
    _, root, _ = git_project
    assert git_tools.checkout_dir(root, root) == root
    assert git_tools.checkout_dir(root / "src", root) == root / "src"  # inside the toplevel


def test_checkout_dir_for_a_linked_worktree(git_project, git, tmp_path):
    _, root, _ = git_project
    wt = (tmp_path / "wt").resolve()
    git(root, "worktree", "add", "-q", "-b", "wt", str(wt))
    assert git_tools.checkout_dir(root, wt) == wt
    assert git_tools.common_dir(wt) == git_tools.common_dir(root)


def test_checkout_dir_for_an_unrelated_repository(git_project, git, tmp_path):
    _, root, _ = git_project
    other = (tmp_path / "other").resolve()
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    assert git_tools.checkout_dir(root, other) is None


def test_checkout_dir_without_git(git_project, tmp_path):
    _, root, _ = git_project
    plain = tmp_path / "plain"
    plain.mkdir()
    assert git_tools.common_dir(plain) is None
    assert git_tools.checkout_dir(root, plain) is None


def test_checkout_dir_returns_none_when_git_times_out(git_project, git, tmp_path, monkeypatch):
    _, root, _ = git_project
    wt = (tmp_path / "wt").resolve()
    git(root, "worktree", "add", "-q", "-b", "wt", str(wt))

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 1)

    monkeypatch.setattr(subprocess, "run", slow)
    assert git_tools.common_dir(root, timeout=1) is None
    assert git_tools.checkout_dir(root, wt, timeout=1) is None


def test_load_module_reports_missing_modules(monkeypatch):
    monkeypatch.setitem(sys.modules, "project_context.zz_absent", None)
    with pytest.raises(ImportError):
        models.load_module("zz_absent")
