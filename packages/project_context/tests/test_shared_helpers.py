"""The shared helpers of ingest, fs_safety, models and git_tools, and the per-hook git budget."""

import hashlib
import os
import subprocess

import pytest

from project_context import (
    continuity,
    git_tools,
    identity,
    models,
    reuse_gate,
    verify_gate,
)
from project_context.fs_safety import file_sha256
from project_context.hooks import handle_hook
from project_context.ingest import keyed, keyed_pair, session_key

SECRET = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def test_state_keys_keep_their_stored_shape():
    # Stored sync_state rows are found by these exact strings: a change orphans old rows.
    assert continuity._key("codex", "s1") == "continuity:codex:s1"
    assert continuity._started_key("codex", "s1") == "continuity-started:codex:s1"
    assert verify_gate._key("claude-code", "s1") == "verify-snapshot:claude-code:s1"
    assert reuse_gate._receipt_key("codex", "s1") == "reuse-preflight:codex:s1"
    assert (
        reuse_gate._receipt_key("codex", "s1", "agent-7")
        == "reuse-preflight:codex:s1:agent:agent-7"
    )


def test_state_keys_never_hold_a_secret_session_id():
    redacted = "redacted:" + hashlib.sha256(SECRET.encode()).hexdigest()
    assert keyed(SECRET) == redacted
    assert session_key("continuity", "codex", SECRET) == f"continuity:codex:{redacted}"
    assert SECRET not in continuity._key("codex", SECRET)
    assert SECRET not in verify_gate._key("codex", SECRET)
    assert SECRET not in reuse_gate._receipt_key("codex", SECRET)


def test_keyed_pair_keys_each_part_and_stringifies():
    assert keyed_pair("codex", "s1") == ("codex", "s1")
    assert keyed_pair("codex", 7) == ("codex", "7")
    assert keyed_pair("codex", SECRET)[1].startswith("redacted:")


def test_file_sha256_matches_hashlib_and_raises_oserror(tmp_path):
    path = tmp_path / "f.bin"
    path.write_bytes(b"abc" * 100_000)
    assert file_sha256(path) == hashlib.sha256(b"abc" * 100_000).hexdigest()
    with pytest.raises(OSError):
        file_sha256(tmp_path / "missing")


def test_read_json_returns_the_default_for_every_bad_file(tmp_path):
    good = tmp_path / "good.json"
    good.write_text('{"a": 1}', encoding="utf-8")
    broken = tmp_path / "broken.json"
    broken.write_text("{nope", encoding="utf-8")
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 100_000, encoding="utf-8")
    listing = tmp_path / "list.json"
    listing.write_text("[1]", encoding="utf-8")
    assert models.read_json(good) == {"a": 1}
    assert models.read_json(broken, "d") == "d"
    assert models.read_json(deep, "d") == "d"
    assert models.read_json(tmp_path / "missing.json", "d") == "d"
    assert models.read_json_object(good, "utf-8") == {"a": 1}
    assert models.read_json_object(listing) == {}
    assert models.read_json_object(broken) == {}
    assert models.read_json_object(tmp_path / "missing.json") == {}


def test_identity_git_failure_semantics_are_unchanged(tmp_path):
    # Outside a repository: no git work happens and the store registers normally.
    plain = tmp_path / "plain"
    plain.mkdir()
    assert git_tools.run(plain, "rev-parse", "--git-common-dir").returncode != 0
    # check=True raises on a failing command, as the enrolment's ls-files call relies on.
    with pytest.raises(subprocess.CalledProcessError):
        git_tools.run(plain, "ls-files", check=True)
    assert identity.git_tools is git_tools


def test_git_queries_are_remembered_only_inside_one_call(git_project, monkeypatch):
    _, root, _ = git_project
    real = subprocess.run
    seen: list[list[str]] = []

    def counting(command, *args, **kwargs):
        seen.append(command)
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting)
    git_tools.head_sha(root)
    git_tools.head_sha(root)
    assert len(seen) == 2  # outside a call nothing is remembered
    seen.clear()
    with git_tools.one_call():
        first = git_tools.head_sha(root)
        assert git_tools.head_sha(root) == first
        assert git_tools.toplevel(root) == git_tools.toplevel(root)
        assert len(seen) == 2  # one head_sha, one toplevel
        git_tools.forget()
        git_tools.head_sha(root)
        assert len(seen) == 3  # forget() drops what was remembered
    seen.clear()
    git_tools.head_sha(root)
    assert len(seen) == 1  # the next call starts empty


def test_a_remembered_answer_never_survives_into_the_next_call(git_project):
    _, root, _ = git_project
    with git_tools.one_call():
        before = git_tools.head_sha(root)
    subprocess.run(
        ["git", "-C", str(root), "commit", "-q", "--allow-empty", "-m", "next"],
        check=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "PATH": os.environ["PATH"],
        },
    )
    with git_tools.one_call():
        assert git_tools.head_sha(root) != before


def test_a_failed_git_query_is_not_remembered(tmp_path, monkeypatch):
    calls: list[int] = []

    def flaky(command, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(command, 1)
        return subprocess.CompletedProcess(command, 0, stdout="abc\n", stderr="")

    monkeypatch.setattr(subprocess, "run", flaky)
    with git_tools.one_call():
        assert git_tools.head_sha(tmp_path) is None
        assert git_tools.head_sha(tmp_path) == "abc"


# Git processes one hook call may start for a registered git project; the per-call cache keeps
# each distinct query to one process. Measured before the cache: prompt 9, start 7, stop 2.
GIT_BUDGET = {"UserPromptSubmit": 5, "SessionStart": 4, "Stop": 2}


@pytest.mark.parametrize("event", sorted(GIT_BUDGET))
def test_one_hook_call_runs_few_git_processes(git_project, fake_spaces, monkeypatch, event):
    engine, root, _ = git_project
    real = subprocess.run
    git_calls: list[list[str]] = []

    def counting(command, *args, **kwargs):
        if isinstance(command, list) and command and command[0] == "git":
            git_calls.append(command)
        return real(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counting)
    payload = {"hook_event_name": event, "session_id": "s", "cwd": str(root)}
    payload.update(prompt="hi", last_assistant_message="done", source="startup")
    handle_hook(engine, "claude-code", payload)
    print("GITCOUNT", event, len(git_calls), [c[3:] for c in git_calls])
    assert len(git_calls) <= GIT_BUDGET[event], git_calls
