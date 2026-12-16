"""Stop-time verification: run the project's check, refuse weakened tests, save a proof file."""

import difflib
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import git_tools, storage
from .fs_safety import file_sha256
from .models import VERIFY_CONTINUATION
from .secret_guard import redact

DEFAULT_TIMEOUT = 300
# Every client: the installer's Stop hook timeout is 360 s (scripts/install-environment.py),
# so the check keeps >= 60 s headroom for capture and context maintenance after it.
STOP_BUDGET_SECONDS = DEFAULT_TIMEOUT
MAX_BLOCKS = 3
_HEAD_TIMEOUT = 3  # begin_turn runs on the prompt hook path
_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_DOC_SUFFIXES = {".md", ".txt", ".rst", ".json", ".toml", ".yaml", ".yml", ".lock", ".ini", ".cfg"}
_TEST_FN = re.compile(
    r"(?m)^\s*(?:async\s+)?def\s+test_\w+|\b(?:it|test)\s*\(\s*['\"`]|^\s*func\s+Test\w+"
)
_ASSERT = re.compile(
    r"\bassert\b|\bexpect\s*\(|\bself\.assert\w+\s*\(|\bassert[A-Z]\w*\s*\(|"
    r"\bt\.(?:Error|Errorf|Fatal|Fatalf)\s*\(|\bpytest\.raises\s*\("
)
_SKIP = re.compile(
    r"pytest\.mark\.(?:skip|xfail)|\b(?:it|test|describe)\.(?:skip|only)\s*\(|"
    r"\bx(?:it|describe)\s*\(|@Disabled\b|\bt\.Skip(?:f|Now)?\s*\(|@unittest\.skip"
)


_git = git_tools.run


def _key(client: str, session: str) -> str:
    from .ingest import session_key  # a secret-bearing session id never reaches sync_state

    return session_key("verify-snapshot", client, session)


def _load(engine: Any, project: str, client: str, session: str) -> Any:
    with engine.connect(project) as db:
        return storage.load_state(db, _key(client, session))


def _save(
    engine: Any, project: str, client: str, session: str, snap: dict[str, Any] | None
) -> None:
    with engine.connect(project) as db:
        storage.save_state(db, _key(client, session), snap, "snapshot")


def turn_snapshot(engine: Any, project: str, client: str, session: str) -> dict[str, Any] | None:
    """A copy of this turn's snapshot; None outside git or before the first prompt."""
    snap = _load(engine, project, client, session)
    return dict(snap) if isinstance(snap, dict) else None


def _nul_paths(result: Any) -> list[str]:
    """Paths from a `-z` git listing: verbatim, never quoted or escaped."""
    return [path for path in result.stdout.split("\0") if path]


def _timeout(timeout: float | None) -> dict[str, Any]:
    """Keyword arguments for git_tools.run: nothing (its default) unless a timeout is given."""
    return {} if timeout is None else {"timeout": timeout}


def _untracked(root: Path, timeout: float | None = None) -> dict[str, int]:
    """Untracked, unignored files with their mtimes; timeout None keeps git_tools' default."""
    listed = _nul_paths(
        _git(root, "ls-files", "-z", "--others", "--exclude-standard", **_timeout(timeout))
    )[:5000]
    found = {}
    for path in listed:
        try:
            found[path] = (root / path).stat().st_mtime_ns
        except OSError:
            continue
    return found


def begin_turn(
    engine: Any, project: str, client: str, session: str, turn: str, cwd: str | None
) -> None:
    previous = _load(engine, project, client, session) or {}
    root = git_tools.toplevel(cwd) if cwd else None
    if root is None:
        _save(engine, project, client, session, None)
        return
    head = git_tools.head_sha(root, timeout=_HEAD_TIMEOUT)
    # If head_sha fails or times out, base falls back to the empty tree and the next Stop verifies.
    base = _git(root, "stash", "create").stdout.strip() or head or _EMPTY_TREE
    snap = {
        "turn": turn,
        "root": str(root),
        "base": base,
        "head": head,
        "untracked": _untracked(root),
        "blocks": 0,
        "verified_state": None,
        "reminded": bool(previous.get("reminded")),
    }
    _save(engine, project, client, session, snap)


_MEMORY_DIR = ".project-memory"


def changed_paths(root: Path, snapshot: dict[str, Any], timeout: float | None = None) -> list[str]:
    """Paths changed since the snapshot: tracked diff plus new or edited untracked files.

    The project's own memory folder at the repository root (store, proofs, resume notes)
    is never a change; a nested directory of that name is. Hook-path callers pass a short
    timeout (raises subprocess.TimeoutExpired); None keeps the Stop path's default.
    A rename lists both its old and new path (rename detection would hide the old one).
    """
    tracked = _nul_paths(
        _git(
            root,
            "diff",
            "-z",
            "--name-only",
            "--no-renames",
            snapshot["base"],
            **_timeout(timeout),
        )
    )
    before = snapshot.get("untracked", {})
    fresh = [p for p, mtime in _untracked(root, timeout).items() if before.get(p) != mtime]
    return sorted(p for p in set(tracked) | set(fresh) if Path(p).parts[:1] != (_MEMORY_DIR,))


def is_doc(path: str) -> bool:
    item = Path(path)
    name = item.name.upper()
    return bool(
        item.suffix.lower() in _DOC_SUFFIXES
        or (item.parts[:1] and item.parts[0] in {"docs", ".github"})
        or name.startswith(("CHANGELOG", "LICENSE"))
    )


_PROSE_SUFFIXES = {".md", ".rst"}
# Folders whose Markdown is test input or expected output, not prose. Names are compared
# lowercased, outer `_`/`-` stripped and `-` read as `_` (`__tests__`, `test-data` count too).
_TEST_DATA_DIRS = {
    "test",
    "tests",
    "spec",
    "fixtures",
    "testdata",
    "test_data",
    "expected",
    "golden",
    "snapshots",
}


def _folder_key(part: str) -> str:
    return part.strip("_-").lower().replace("-", "_")


def is_prose(path: str) -> bool:
    """Pure prose a turn may add after a pass without re-running the check: a CHANGELOG
    (the record check asks for one), or a .md/.rst file outside test and fixture folders.

    Narrower than is_doc: config files, .txt build inputs (requirements.txt, CMakeLists.txt),
    test fixtures and docs/ or .github/ code still change the verified state.
    """
    item = Path(path)
    if item.name.upper().startswith("CHANGELOG"):
        return True
    in_test_data = any(_folder_key(part) in _TEST_DATA_DIRS for part in item.parts[:-1])
    return item.suffix.lower() in _PROSE_SUFFIXES and not in_test_data


def _is_test(path: str) -> bool:
    item = Path(path)
    name = item.name
    return (
        bool(re.match(r"^test_.*\.py$|.*_test\.(?:py|go)$", name))
        or ".test." in name
        or ".spec." in name
        or bool({"tests", "test", "__tests__", "spec"} & set(item.parts[:-1]))
    )


def _name_status(root: Path, base: str) -> tuple[dict[str, str], dict[str, str]]:
    """Tracked changes since base with rename detection: ({path: status letter}, {new: old}).

    `-z --name-status` writes NUL-separated fields: a status, then one path, or two paths
    (old, new) for a rename or copy (status R### / C###).
    """
    fields = _nul_paths(_git(root, "diff", "-z", "--name-status", "-M", base))
    statuses: dict[str, str] = {}
    renames: dict[str, str] = {}
    index = 0
    while index < len(fields):
        status = fields[index][:1]
        if status in {"R", "C"} and index + 2 < len(fields):
            old, new = fields[index + 1], fields[index + 2]
            statuses[new] = status
            if status == "R":
                statuses[old] = "D"
                renames[new] = old
            index += 3
        elif index + 1 < len(fields):
            statuses[fields[index + 1]] = status
            index += 2
        else:
            break
    return statuses, renames


_RENAME_SIMILARITY = 0.5  # git's default -M threshold
_MAX_PAIRING = 20  # deleted x new test files compared for an unstaged move
_MAX_PAIRING_CHARS = 200_000  # larger files are not compared
_PAIRING_BUDGET = 2.0  # seconds of wall clock for all unstaged-move pairing in one Stop
PAIRING_STOPPED = "rename pairing stopped early"


def _test_renames(root: Path, base: str, tests: list[str]) -> tuple[dict[str, str], bool]:
    """({new test path: old test path} for tests moved this turn, pairing stopped early).

    A staged move comes from git's rename detection. An unstaged move (a deleted tracked test
    plus an untracked new test) is paired when the contents are at least 50% similar, like
    git's own -M, compared line by line (cheap pre-filters first). A test moved to a non-test
    path is not a rename: its old path is deleted.

    Bounded: all unstaged pairing shares _PAIRING_BUDGET seconds. When it is spent, pairing
    stops and every unpaired old test is judged as deleted (the safe direction), with the
    second value True so the block reason says so.

    Limit: pairing only picks which old content a new file is compared with; the weakening
    rules then compare counts (test cases, assertions, skip markers), not which tests they are.
    """
    statuses, renames = _name_status(root, base)
    wanted = set(tests)
    pairs = {new: old for new, old in renames.items() if new in wanted and old in wanted}
    paired = set(pairs) | set(pairs.values())
    deleted = [p for p in tests if p not in paired and statuses.get(p) == "D"][:_MAX_PAIRING]
    fresh = [
        p for p in tests if p not in paired and statuses.get(p, "A") == "A" and (root / p).is_file()
    ][:_MAX_PAIRING]
    if not deleted or not fresh:
        return pairs, False
    deadline = time.monotonic() + _PAIRING_BUDGET
    lines: dict[str, list[str] | None] = {}

    def new_lines(path: str) -> list[str] | None:
        if path not in lines:
            try:
                text = (root / path).read_text(errors="ignore")
            except OSError:
                text = None
            lines[path] = text.splitlines() if text and len(text) <= _MAX_PAIRING_CHARS else None
        return lines[path]

    for old in deleted:
        if time.monotonic() >= deadline:
            return pairs, True
        shown = _git(root, "show", f"{base}:{old}")
        if shown.returncode != 0 or not fresh or len(shown.stdout) > _MAX_PAIRING_CHARS:
            continue  # unpaired: judged as deleted
        old_lines = shown.stdout.splitlines()
        scored = []
        for new in fresh:
            if time.monotonic() >= deadline:
                return pairs, True
            candidate = new_lines(new)
            if candidate is None:
                continue
            matcher = difflib.SequenceMatcher(None, old_lines, candidate)
            if (
                matcher.real_quick_ratio() >= _RENAME_SIMILARITY
                and matcher.quick_ratio() >= _RENAME_SIMILARITY
            ):
                scored.append((matcher.ratio(), new))
        best = max(scored, default=None)
        if best and best[0] >= _RENAME_SIMILARITY:
            pairs[best[1]] = old
            fresh.remove(best[1])
    return pairs, False


def _weakening(root: Path, base: str, tests: list[str]) -> list[str]:
    """Weakened tests (deleted, fewer test cases or assertions, new skip markers).

    A renamed test is judged by its new content against its old content; a pure rename, or a
    rename with edits that remove nothing, is not weakening. When unstaged-move pairing ran
    out of time, a deleted test's finding says so (it may have been moved).
    """
    pairs, stopped = _test_renames(root, base, tests)
    deleted_note = f" ({PAIRING_STOPPED})" if stopped else ""
    moved = set(pairs.values())
    findings = []
    for path in tests:
        if path in moved:
            continue  # judged under its new path
        old_path = pairs.get(path, path)
        label = f"{old_path} -> {path}" if old_path != path else path
        old_result = _git(root, "show", f"{base}:{old_path}")
        if old_result.returncode != 0:
            continue
        old = old_result.stdout
        target = root / path
        if not target.exists():
            findings.append(f"{label}: test file deleted{deleted_note}")
            continue
        new = target.read_text(errors="ignore")
        for kind, pattern in (("test cases", _TEST_FN), ("assertions", _ASSERT)):
            before, after = len(pattern.findall(old)), len(pattern.findall(new))
            if after < before:
                findings.append(f"{label}: fewer {kind} ({before} -> {after})")
        if len(_SKIP.findall(new)) > len(_SKIP.findall(old)):
            findings.append(f"{label}: new skip/xfail/only marker")
    return findings


def detect_command(root: Path) -> str | None:
    package = root / "package.json"
    if package.is_file():
        try:
            test = json.loads(package.read_text()).get("scripts", {}).get("test")
        except (OSError, ValueError, AttributeError):
            test = None
        if isinstance(test, str) and test.strip() and "no test specified" not in test:
            if (root / "pnpm-lock.yaml").exists():
                return "pnpm test"
            if (root / "yarn.lock").exists():
                return "yarn test"
            return "npm test"

    def text(name: str) -> str:
        path = root / name
        return path.read_text(errors="ignore") if path.is_file() else ""

    if (
        (root / "pytest.ini").is_file()
        or "[tool.pytest" in text("pyproject.toml")
        or "[tool:pytest]" in text("setup.cfg")
    ):
        return "uv run pytest -q" if (root / "uv.lock").exists() else "python3 -m pytest -q"
    if re.search(r"(?m)^test\s*:", text("Makefile")):
        return "make test"
    if (root / "Cargo.toml").is_file():
        return "cargo test"
    if (root / "go.mod").is_file():
        return "go test ./..."
    return None


def command_config(
    engine: Any,
    project: str,
    command: str | None,
    timeout: int | None,
    clear: bool,
    root: Path | None = None,
) -> dict[str, Any]:
    if not clear and command is not None and not command.strip():
        raise ValueError("verify command is blank; give a command or use --clear")
    if not clear and command and timeout is not None and timeout > STOP_BUDGET_SECONDS:
        raise ValueError(
            f"--timeout {timeout} exceeds the Stop hook budget of {STOP_BUDGET_SECONDS} seconds"
        )
    with engine.connect(project) as db:
        if clear:
            db.execute("DELETE FROM metadata WHERE key='verify_command'")
        elif command:
            seconds = min(max(int(timeout or DEFAULT_TIMEOUT), 1), STOP_BUDGET_SECONDS)
            db.execute(
                "INSERT INTO metadata(key,value) VALUES('verify_command',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps({"command": command, "timeout": seconds}),),
            )
        row = db.execute("SELECT value FROM metadata WHERE key='verify_command'").fetchone()
    if row:
        return dict(json.loads(row[0]), source="configured")
    root = root or engine.project_root(project)
    return {"command": detect_command(root), "timeout": DEFAULT_TIMEOUT, "source": "detected"}


def public_config(config: dict[str, Any]) -> dict[str, Any]:
    """The configuration with secrets removed from the command, for display."""
    command = config.get("command")
    return dict(config, command=redact(command) if command else command)


def _run(command: str, root: Path, timeout: int) -> tuple[int | None, str, float]:
    started = time.monotonic()
    # Own process group, so a timeout kills the whole tree (npm -> node, pytest-xdist workers).
    proc = subprocess.Popen(
        command,
        shell=True,
        cwd=root,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
        code: int | None = proc.returncode
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        out, _ = proc.communicate()
        code = None
    git_tools.forget()  # the check may have committed, switched branch or edited files
    output = (out or b"").decode(errors="replace")
    return code, redact(output), time.monotonic() - started


_SUBMODULE_TIMEOUT = 3


def _stat_mark(info: os.stat_result) -> str:
    return f"{info.st_mtime_ns}:{info.st_size}"


def _fingerprint(path: Path) -> str:
    """One changed path's current state.

    A regular file: executable bit + content hash (its stat when unreadable). A symlink: its
    target plus the target's stat. A directory (a submodule's gitlink): its checked-out commit.
    Never opens anything else (a FIFO or device could block the Stop hook).

    Limit: a symlink to a directory is fingerprinted by that directory's own stat (mtime,
    size), so an edit to a file inside the linked directory is not seen.
    """
    try:
        info = path.lstat()
    except OSError:
        return "missing"
    if stat.S_ISLNK(info.st_mode):
        try:
            target = os.readlink(path)
        except OSError:
            return "link"
        try:
            return f"link:{target}:{_stat_mark(path.stat())}"
        except OSError:  # dangling
            return f"link:{target}"
    if stat.S_ISDIR(info.st_mode):
        return f"dir:{git_tools.head_sha(path, timeout=_SUBMODULE_TIMEOUT)}"
    if not stat.S_ISREG(info.st_mode):
        return "other"
    try:
        content = file_sha256(path)
    except OSError:
        return "unreadable:" + _stat_mark(info)
    return ("x:" if info.st_mode & 0o111 else "-:") + content


def _state(root: Path, changed: list[str]) -> str:
    """Fingerprint of the changed paths that are not pure prose (paths, contents, mode).

    Prose (is_prose: a CHANGELOG line, .md/.rst outside test/fixture folders) is left out, so recording a turn after
    a pass never re-runs the check; any source or config edit, addition, deletion, rename or
    mode change does.

    Limit: an untracked, unignored artifact the check itself rewrites (a coverage or report
    .json, for example) changes the state, so the next Stop re-runs the check.
    """
    digest = hashlib.sha256()
    for path in changed:
        if not is_prose(path):
            digest.update(json.dumps([path, _fingerprint(root / path)]).encode() + b"\n")
    return digest.hexdigest()


def _proof(engine: Any, project: str, client: str, lines: list[str]) -> Path | None:
    folder = engine.project_root(project) / ".project-memory" / "proofs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{datetime.now().strftime('%Y-%m-%d-%H%M%S')}-{client}.md"
        path.write_text("\n".join(lines) + "\n")
        return path
    except OSError:
        return None


def check_stop(
    engine: Any,
    project: str,
    client: str,
    session: str,
    payload: dict[str, Any],
    changed: list[str] | None = None,
) -> dict[str, Any]:
    """The Stop verdict; `changed` is this Stop's changed_paths when the caller has it."""
    snap = _load(engine, project, client, session)
    if not snap:
        return {}
    root = Path(snap["root"])
    message = str(payload.get("last_assistant_message") or "")
    if changed is None:
        changed = changed_paths(root, snap)
    source = [path for path in changed if not is_doc(path)]
    if not source:
        return {}
    state = _state(root, changed)
    if snap.get("verified_state") == state:
        return {}
    project_root = Path(engine.project_root(project)).resolve()
    work_dir = git_tools.checkout_dir(project_root, root)
    if work_dir is None:
        return {
            "systemMessage": "Verification skipped: this session's repository is outside the "
            f"project ({project_root}), so its changes were not checked."
        }
    header = [f"# Verification proof ({client})", "", "Changed source files:"]
    header += [f"- {path}" for path in source]
    if re.search(r"(?m)^\s*BLOCKED:\s*\S", message):
        proof = _proof(
            engine, project, client, header + ["", "Status: BLOCKED (reported by assistant)"]
        )
        return {
            "systemMessage": f"Verification skipped: the assistant reported BLOCKED. Proof: {proof}"
        }
    findings = _weakening(root, snap["base"], [p for p in changed if _is_test(p)])
    explained = len(re.findall(r"(?m)^\s*TEST-CHANGE:\s*\S", message))
    unexplained = findings[explained:]
    config = command_config(engine, project, None, None, False, work_dir)
    command = config.get("command")
    shown = public_config(config)["command"]
    if not command and not unexplained:
        if snap.get("reminded"):
            return {}
        snap["reminded"] = True
        _save(engine, project, client, session, snap)
        return {
            "systemMessage": "No check command found for this project. Say how this change was "
            'verified, or set one: project-context verify-command <project> "<command>".'
        }
    timeout = min(int(config.get("timeout") or DEFAULT_TIMEOUT), STOP_BUDGET_SECONDS)
    code, output, duration = _run(command, work_dir, timeout) if command else (0, "", 0.0)
    lines = header + ["", f"Command: {shown or '(none)'}", f"exit code: {code}"]
    lines += [f"Duration: {duration:.1f}s", "", "Weakening findings:"]
    lines += [f"- {item}" for item in findings] or ["- none"]
    lines += ["", "Output (last 200 lines):", "```", *output.splitlines()[-200:], "```"]
    proof = _proof(engine, project, client, lines)
    if code is None:
        return {
            "systemMessage": f"Not verified: `{shown}` timed out after {timeout}s. Proof: {proof}"
        }
    if code == 0 and not unexplained:
        snap["verified_state"] = state
        _save(engine, project, client, session, snap)
        return {"systemMessage": f"Verified: `{shown or 'no command'}` passed. Proof: {proof}"}
    if snap.get("blocks", 0) >= MAX_BLOCKS:
        return {
            "systemMessage": f"Not verified after {MAX_BLOCKS} attempts; tell the user what is "
            f"still failing. Proof: {proof}"
        }
    snap["blocks"] = snap.get("blocks", 0) + 1
    _save(engine, project, client, session, snap)
    problems = []
    if code:
        problems.append(f"`{shown}` exited {code}.")
    if unexplained:
        problems.append(
            "Tests were weakened without a TEST-CHANGE line: " + "; ".join(unexplained) + "."
        )
    return {
        "decision": "block",
        "reason": VERIFY_CONTINUATION
        + "Verification failed before finishing: "
        + " ".join(problems)
        + f" Proof: {proof}. Fix it and finish again; explain each intended test change on its "
        "own line starting 'TEST-CHANGE:', or start a line with 'BLOCKED:' if it cannot be done.",
    }


_RESULT_LABELS = (
    ("Verified", "passed"),
    ("Not verified", "not_verified"),
    ("Verification skipped", "skipped"),
    ("No check command", "no_command"),
    ("verification unavailable", "unavailable"),
)


def result_label(verdict: dict[str, Any]) -> str | None:
    """A short label for a Stop verdict, for the session log."""
    if verdict.get("decision") == "block":
        return "failed"
    message = str(verdict.get("systemMessage") or "")
    return next((label for prefix, label in _RESULT_LABELS if message.startswith(prefix)), None)


# Parses the passing message that check_stop itself writes (one format, one module).
_PASSED = re.compile(r"^Verified: `(?P<command>.*)` passed\. Proof: (?P<proof>\S.*)$", re.DOTALL)


def passed_proof(verdict: dict[str, Any]) -> tuple[str, str] | None:
    """(command, proof path) of a passing Stop verdict; None for any other verdict.

    A pass whose proof could not be written has no proof path and also returns None.
    """
    if verdict.get("decision") == "block":
        return None
    match = _PASSED.match(str(verdict.get("systemMessage") or ""))
    if match is None or match["proof"] == "None":
        return None
    return match["command"], match["proof"]
