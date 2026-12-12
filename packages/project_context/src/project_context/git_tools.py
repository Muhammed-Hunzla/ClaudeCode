"""Shared git subprocess helpers for hooks, the verify gate and continuity."""

import subprocess
from pathlib import Path

DEFAULT_GIT_TIMEOUT = 15


def run(
    root: Path | str, *args: str, timeout: float = DEFAULT_GIT_TIMEOUT
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _output(path: Path | str, args: tuple[str, ...], timeout: float) -> str | None:
    """Trimmed stdout of a successful git command; None on failure, empty output or no git."""
    try:
        result = run(path, *args, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    text = result.stdout.strip()
    return text if result.returncode == 0 and text else None


def toplevel(path: Path | str, timeout: float = DEFAULT_GIT_TIMEOUT) -> Path | None:
    """The resolved work-tree root containing path; None outside git or on any git failure."""
    text = _output(path, ("rev-parse", "--show-toplevel"), timeout)
    return Path(text).resolve() if text else None


def common_dir(path: Path | str, timeout: float = DEFAULT_GIT_TIMEOUT) -> Path | None:
    """The resolved repository (common git) directory of path; None outside git or on failure."""
    text = _output(path, ("rev-parse", "--git-common-dir"), timeout)
    return (Path(path) / text).resolve() if text else None


def checkout_dir(
    project_root: Path, toplevel_dir: Path, timeout: float = DEFAULT_GIT_TIMEOUT
) -> Path | None:
    """Where the project's files live in the session's checkout (toplevel_dir).

    The project root itself when it is inside that checkout; the matching directory of a linked
    worktree of the same repository; None for an unrelated repository or any git failure.
    """
    project_root, toplevel_dir = project_root.resolve(), toplevel_dir.resolve()
    if project_root.is_relative_to(toplevel_dir):
        return project_root
    common = common_dir(toplevel_dir, timeout)
    if common is None or common != common_dir(project_root, timeout):
        return None
    own = toplevel(project_root, timeout=timeout)
    if own is None:
        return None
    return toplevel_dir / project_root.relative_to(own)


def branch_name(path: Path | str, timeout: float = DEFAULT_GIT_TIMEOUT) -> str | None:
    """The checked-out branch's short name; None when detached, outside git or on failure."""
    return _output(path, ("symbolic-ref", "--quiet", "--short", "HEAD"), timeout)


def head_sha(
    path: Path | str, short: bool = False, timeout: float = DEFAULT_GIT_TIMEOUT
) -> str | None:
    """HEAD's commit id (abbreviated when short); None before the first commit or outside git."""
    flags = ("--short",) if short else ()
    return _output(path, ("rev-parse", "--verify", "--quiet", *flags, "HEAD"), timeout)


def branch_label(
    path: Path | str | None, timeout: float = DEFAULT_GIT_TIMEOUT, known_repo: bool = False
) -> str:
    """The branch name, `detached-<short sha>` for a detached HEAD, or `no-git`.

    known_repo: the caller already resolved a work-tree root for path, so skip that check.
    """
    if path is None or (not known_repo and toplevel(path, timeout=timeout) is None):
        return "no-git"
    name = branch_name(path, timeout=timeout)
    if name:
        return name
    sha = head_sha(path, short=True, timeout=timeout)
    return f"detached-{sha}" if sha else "no-git"
