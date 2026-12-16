"""Memory isolation by space (spec §4.6) and the confirmed profile (spec §5.7)."""

import json
import os
import sqlite3
import subprocess
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from project_context import (
    cli,
    health,
    imports,
    knowledge,
    maintenance,
    retrieval,
    space_layout,
    spaces,
    wall_guard,
)
from project_context.engine import Engine
from project_context.hooks import handle_hook
from project_context.identity import Identity

UNKNOWN = "Unknown project ID"


@pytest.fixture
def memory(work_spaces, tmp_path, engine):
    """Projects in Acme, Beta and Personal, plus one outside the work root (personal)."""
    folders = {
        "acme": work_spaces.acme / "repo",
        "beta": work_spaces.beta / "repo",
        "mine": work_spaces.personal / "repo",
        "loose": tmp_path / "elsewhere" / "loose",
    }
    folders["loose"].mkdir(parents=True)
    ids = {
        name: engine.register(folder, f"{name}-app")["project_id"]
        for name, folder in folders.items()
    }
    engine.space = None
    return SimpleNamespace(engine=engine, ids=ids, folders=folders, spaces=work_spaces)


def _event(engine, project, text, source_id=None):
    return engine.record_event(
        project,
        {
            "source": "codex",
            "session_id": "x",
            "source_id": source_id or uuid.uuid4().hex,
            "role": "user",
            "body": text,
        },
    )["event_id"]


def _unknown_message(call):
    with pytest.raises(ValueError) as caught:
        call()
    return str(caught.value)


def _prompt(engine, cwd, prompt, session="s1", client="codex"):
    out = handle_hook(
        engine,
        client,
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": session,
            "cwd": str(cwd),
            "prompt": prompt,
        },
    )
    return out["hookSpecificOutput"]["additionalContext"]


EXPECTED = {"acme": {"acme"}, "beta": {"beta"}, "personal": {"mine", "loose"}}


def test_space_projects_groups_projects_by_space(memory):
    e, ids = memory.engine, memory.ids
    for space_id, names in EXPECTED.items():
        space = spaces.space_for_path(memory.folders[next(iter(names))])
        assert space.id == space_id
        assert retrieval.space_projects(e, space) == {ids[name] for name in names}


@pytest.mark.parametrize("space_id", sorted(EXPECTED))
def test_each_space_sees_only_its_own_projects_everywhere(memory, space_id):
    e, ids = memory.engine, memory.ids
    _event(e, ids["beta"], "violet launch plan beta")
    _event(e, ids["mine"], "violet launch plan personal")
    own = EXPECTED[space_id]
    e.space = spaces.space_for_path(memory.folders[next(iter(own))])
    assert {p["project_id"] for p in e.projects()} == {ids[name] for name in own}
    random_id = str(uuid.uuid4())
    baseline = _unknown_message(lambda: e.project_root(random_id))
    assert baseline == UNKNOWN
    for name, project in ids.items():
        if name in own:
            assert e.search_context(project, "violet")["status"] in {"ok", "no_hits"}
            continue
        calls = (
            lambda p=project: e.project_root(p),
            lambda p=project: e.search_context(p, "violet"),
            lambda p=project: e.fetch_evidence(p, []),
            lambda p=project: e.prepare_prompt(p, "codex", "s", "t", "r", "violet"),
            lambda p=project: e.bind_session("codex", "s", p),
            lambda p=project: retrieval.read_only_search(e, p, "violet"),
        )
        for call in calls:
            assert _unknown_message(call) == baseline  # exactly the unknown-project wording
        for ref in (project, f"{name}-app", str(memory.folders[name].resolve())):
            resolved = e.resolve_project("codex", "s", ref)
            assert resolved == {"status": "needs_project", "candidates": []}
        by_root = e.resolve_project("codex", "fresh", None, [memory.folders[name]])
        assert by_root == {"status": "needs_project", "candidates": []}


def test_invalid_space_sees_no_project_even_one_registered_inside_it(memory):
    e = memory.engine
    nested = memory.folders["acme"] / "walled"
    nested.mkdir()
    (nested / space_layout.MARKER).write_text(space_layout.marker_text("nested", "N"))
    inner = e.register(nested, "inner")["project_id"]
    sealed = spaces.space_for_path(nested)
    assert sealed.id.startswith("invalid:")
    assert retrieval.space_projects(e, sealed) == set()
    e.space = sealed
    assert e.projects() == []
    assert _unknown_message(lambda: e.search_context(inner, "x")) == UNKNOWN
    e.space = spaces.space_for_path(memory.folders["acme"])
    assert inner not in {p["project_id"] for p in e.projects()}


def test_hook_mention_lookup_never_returns_another_space(memory):
    e, ids = memory.engine, memory.ids
    _event(e, ids["beta"], "violet launch plan for beta only")
    # Both events match the prompt as pointers (coverage threshold), so only the wall keeps beta's
    # out; the acme one proves the lookup ran in the session's own space.
    _event(e, ids["acme"], "violet launch plan acme roadmap notes")
    text = _prompt(
        e,
        memory.folders["acme"],
        f"what is the violet launch plan in project beta-app ({ids['beta']}, "
        f"{memory.folders['beta'].resolve()})",
    )
    assert e.space.id == "acme"
    assert "for beta only" not in text
    assert "violet launch plan acme roadmap" in text


def test_session_that_changes_into_another_company_keeps_its_pinned_space(memory):
    e, ids = memory.engine, memory.ids
    _event(e, ids["beta"], "violet secret beta plan")
    _prompt(e, memory.folders["acme"], "hello", session="moving")
    assert e.space.id == "acme"
    text = _prompt(e, memory.folders["beta"], "violet plan in project beta-app", session="moving")
    assert e.space.id == "acme"  # the pin decides, not the new cwd
    assert "violet secret beta plan" not in text
    # An unregistered folder in the other company is never auto-enrolled by the session.
    fresh = memory.spaces.beta / "fresh"
    fresh.mkdir()
    before = Identity.projects(e)
    spaces.pin_space(None, None, "codex", "moving-2", str(memory.folders["acme"]))
    text = _prompt(e, fresh, "anything", session="moving-2")
    assert e.space.id == "acme"
    assert "No project evidence was searched" in text
    assert Identity.projects(e) == before
    assert not (fresh / ".project-memory").exists() and not (fresh / ".gitignore").exists()


def _pin_record(client, session, record):
    with sqlite3.connect(spaces.state_dir() / "spaces.sqlite") as db:
        db.execute(
            "UPDATE pins SET record=? WHERE client=? AND session=?", (record, client, session)
        )


def _sealed_session(memory, cwd, session, prompt="violet"):
    e = memory.engine
    for name in memory.ids:
        _event(e, memory.ids[name], f"violet {name} evidence")
    text = _prompt(e, cwd, prompt, session=session)
    assert e.space is not None and e.space.id.startswith("invalid:")
    assert e.projects() == []
    assert "violet" not in text
    # Final fix B1: a fixed visible notice, not the "unresolved" text or silence.
    assert "project context and Stop checks skipped" in text
    return e.space


def test_corrupt_pin_seals_memory(memory):
    spaces.pin_space(None, None, "codex", "bad", str(memory.folders["acme"]))
    _pin_record("codex", "bad", "not json")
    assert _sealed_session(memory, memory.folders["acme"], "bad").id == spaces.PIN_CORRUPT


def test_unavailable_pin_store_seals_memory(memory, monkeypatch):
    def busy(*_args):
        return spaces.make_space(spaces.PIN_STORE_UNAVAILABLE, "company", Path("/"))

    monkeypatch.setattr(spaces, "pinned_space", busy)
    _sealed_session(memory, memory.folders["acme"], "busy")


def test_unpinnable_session_seals_memory(memory, monkeypatch):
    def broken(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(spaces, "pin_space", broken)
    _sealed_session(memory, memory.folders["acme"], "unpinnable")


def test_session_in_walled_folder_seals_memory(memory):
    stray = memory.folders["mine"] / "stray"
    stray.mkdir()
    (stray / space_layout.MARKER).write_text(space_layout.marker_text("stray", "S"))
    space = _sealed_session(memory, stray, "walled")
    assert space.id == "invalid:" + str(stray.resolve())


def test_memory_space_is_the_wall_guards_pinned_space(memory):
    payload = {"session_id": "same", "cwd": str(memory.folders["acme"])}
    assert wall_guard.memory_space(payload, memory.engine, "codex").id == "acme"
    moved = dict(payload, cwd=str(memory.folders["beta"]))
    assert wall_guard.session_space(moved, memory.engine, "codex").id == "acme"
    assert wall_guard.memory_space(moved, memory.engine, "codex").id == "acme"


def test_symlinked_project_root_belongs_to_the_space_it_really_is_in(memory):
    e, ids = memory.engine, memory.ids
    link = memory.spaces.personal / "link-to-beta"
    link.symlink_to(memory.folders["beta"], target_is_directory=True)
    assert e.register(link)["project_id"] == ids["beta"]
    # A registry row naming the symlink (an older registration) is judged by its real folder.
    with sqlite3.connect(e.registry) as db:
        db.execute("UPDATE projects SET root=? WHERE project_id=?", (str(link), ids["beta"]))
    e.space = spaces.space_for_path(memory.folders["mine"])
    assert ids["beta"] not in {p["project_id"] for p in e.projects()}
    e.space = spaces.space_for_path(memory.folders["beta"])
    assert ids["beta"] in {p["project_id"] for p in e.projects()}
    upper = Path(str(memory.folders["acme"]).replace("/Acme/", "/ACME/"))
    if upper.exists():  # case-insensitive volume: identity, not spelling, decides
        assert spaces.space_for_path(upper).id == "acme"


def test_no_spaces_at_all_behaves_exactly_as_before(
    tmp_path, engine, monkeypatch, capsys, mcp_tools
):
    folders = [tmp_path / "one", tmp_path / "two"]
    ids = []
    for folder in folders:
        folder.mkdir()
        ids.append(engine.register(folder)["project_id"])
    _event(engine, ids[1], "violet plan of two")
    text = _prompt(engine, folders[0], "violet plan in project two")
    assert engine.space is None
    assert "violet plan of two" in text
    assert not (spaces.state_dir() / "spaces.sqlite").exists()  # nothing pinned
    monkeypatch.chdir(folders[0])
    assert cli.main(["--registry", str(engine.registry_dir), "projects"]) == 0
    assert sorted(p["project_id"] for p in json.loads(capsys.readouterr().out)) == sorted(ids)
    fresh = Engine(tmp_path / "registry")
    tools = mcp_tools(fresh)
    assert fresh.space.id == "personal"  # with no markers every project is personal
    assert sorted(p["project_id"] for p in fresh.projects()) == sorted(ids)
    assert "violet plan of two" in json.dumps(tools["search_context"](ids[1], "violet"))


def test_mcp_tools_are_scoped_to_the_launching_space(memory, mcp_tools, monkeypatch):
    e, ids = memory.engine, memory.ids
    monkeypatch.chdir(memory.folders["acme"])
    tools = mcp_tools(e)
    assert e.space.id == "acme"
    resolved = tools["resolve_project"]("codex", "s", "beta-app")
    assert resolved == {"status": "needs_project", "candidates": []}
    for call in (
        lambda: tools["search_context"](ids["beta"], "violet"),
        lambda: tools["fetch_evidence"](ids["mine"], []),
        lambda: tools["bind_session"]("codex", "s", ids["beta"]),
    ):
        assert _unknown_message(call) == UNKNOWN
    _event(e, ids["acme"], "violet acme note")
    assert "violet acme note" in json.dumps(tools["search_context"](ids["acme"], "violet"))


def test_mcp_prefers_claude_project_dir(memory, mcp_tools, monkeypatch):
    monkeypatch.chdir(memory.folders["acme"])
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(memory.folders["beta"]))
    mcp_tools(memory.engine)
    assert memory.engine.space.id == "beta"


def _cli(memory, *args):
    return cli.main(["--registry", str(memory.engine.registry_dir), *args])


def test_cli_retrieval_commands_are_scoped(memory, monkeypatch, capsys):
    ids = memory.ids
    _event(memory.engine, ids["beta"], "violet beta")
    monkeypatch.chdir(memory.folders["acme"])
    assert _cli(memory, "projects") == 0
    assert [p["project_id"] for p in json.loads(capsys.readouterr().out)] == [ids["acme"]]
    for args in (
        ("search", ids["beta"], "violet"),
        ("fetch", ids["beta"], "x"),
        (
            "prepare",
            ids["beta"],
            json.dumps(
                {
                    "client": "codex",
                    "session_id": "s",
                    "turn_id": "t",
                    "prompt_revision": "r",
                    "prompt": "violet",
                }
            ),
        ),
        ("resolve", "--client", "codex", "--session", "s", "--project", ids["beta"]),
    ):
        code = _cli(memory, *args)
        captured = capsys.readouterr()
        if args[0] == "resolve":
            assert code == 0 and json.loads(captured.out)["candidates"] == []
        else:
            assert code == 1 and json.loads(captured.err)["message"] == UNKNOWN
    # User-run admin commands reach another space only with the user's --any-space.
    assert _cli(memory, "doctor", ids["beta"]) == 1
    assert json.loads(capsys.readouterr().err)["message"] == UNKNOWN
    assert _cli(memory, "doctor", ids["beta"], "--any-space", "--check", "rule_budget") == 0
    assert json.loads(capsys.readouterr().out)["project_id"] == ids["beta"]


def test_scoped_doctor_with_every_check_names_no_other_space(memory, monkeypatch, capsys):
    """Health runs over every registered store but prints counts only, never another space."""
    monkeypatch.chdir(memory.folders["acme"])
    _cli(memory, "doctor", memory.ids["acme"], "--no-network")
    out = capsys.readouterr().out
    assert json.loads(out)["project_id"] == memory.ids["acme"]
    assert len(json.loads(out)["health"]["checks"]) == len(health.CHECKS)
    for name in ("beta", "mine", "loose"):
        assert memory.ids[name] not in out
        assert f"{name}-app" not in out
        assert str(memory.folders[name]) not in out
    for folder in (memory.spaces.beta, memory.spaces.personal):
        assert str(folder) not in out and folder.name not in out


def test_cli_without_any_space_marker_lists_everything_in_personal(memory, monkeypatch, capsys):
    monkeypatch.chdir(memory.folders["loose"])
    assert _cli(memory, "projects") == 0
    listed = {p["project_id"] for p in json.loads(capsys.readouterr().out)}
    assert listed == {memory.ids["mine"], memory.ids["loose"]}


# --- profile -------------------------------------------------------------------------------


def _fact(e, project, text, subject=None, status="confirmed", metadata=None):
    event = _event(e, project, text)
    e.record_record(
        project,
        "requirement",
        text,
        [event],
        status,
        body=text,
        subject_key=subject,
        metadata=metadata or {},
    )


@pytest.fixture
def profiled(memory):
    e, ids = memory.engine, memory.ids
    _fact(e, ids["mine"], "Keep reports short", "profile:reports")
    _fact(e, ids["loose"], "Answer in plain English", metadata={"tags": ["profile"]})
    _fact(e, ids["mine"], "Maybe likes tables", "profile:tables", status="proposed")
    _fact(e, ids["mine"], "Ship on Fridays", "release:day")
    _fact(e, ids["acme"], "Acme work uses British spelling", "profile:spelling")
    _fact(e, ids["beta"], "Beta prefers YAML", "profile:format")
    return memory


def test_profile_holds_only_its_own_spaces_confirmed_profile_facts(profiled):
    # 2026-12-10 user decision ("Personal only"): a profile never crosses spaces.
    assert knowledge.PROFILE_CROSSES_SPACES is False
    e, ids = profiled.engine, profiled.ids
    text = knowledge.profile_text(e, ids["acme"])
    assert text == "Profile (confirmed):\n- Acme work uses British spelling"
    beta = knowledge.profile_text(e, ids["beta"])
    assert beta == "Profile (confirmed):\n- Beta prefers YAML"
    personal = knowledge.profile_text(e, ids["mine"])
    for expected in ("Keep reports short", "plain English"):
        assert expected in personal
    for hidden in ("British", "YAML", "tables", "Fridays"):
        assert hidden not in personal


def test_profile_is_empty_for_a_walled_project_and_respects_engine_scope(profiled):
    e, ids = profiled.engine, profiled.ids
    nested = profiled.folders["acme"] / "walled"
    nested.mkdir()
    (nested / space_layout.MARKER).write_text(space_layout.marker_text("nested", "N"))
    inner = e.register(nested, "inner")["project_id"]
    assert knowledge.profile_text(e, inner) == ""
    e.space = spaces.space_for_path(profiled.folders["beta"])
    assert _unknown_message(lambda: knowledge.profile_text(e, ids["acme"])) == UNKNOWN


def test_profile_is_capped_at_two_kilobytes(memory):
    e, ids = memory.engine, memory.ids
    for index in range(80):
        _fact(e, ids["mine"], f"Preference {index} {uuid.uuid4().hex}", f"profile:p{index}")
    _fact(e, ids["mine"], "Long " + "word " * 200, "profile:long")
    text = knowledge.profile_text(e, ids["mine"])
    assert len(text.encode()) <= knowledge.PROFILE_BYTES
    assert all(len(line) <= knowledge.PROFILE_FACT_CHARS + 2 for line in text.splitlines())
    assert text.splitlines()[1].startswith("- Long")  # newest first


def test_write_profile_writes_one_file_per_space(profiled):
    e, ids = profiled.engine, profiled.ids
    acme = knowledge.write_profile(e, ids["acme"])
    beta = knowledge.write_profile(e, ids["beta"])
    personal = knowledge.write_profile(e, ids["mine"])
    folder = spaces.state_dir() / "profiles"
    assert (acme, beta, personal) == (
        folder / "acme.md",
        folder / "beta.md",
        folder / "personal.md",
    )
    for path, name in ((acme, "acme"), (beta, "beta"), (personal, "mine")):
        space = spaces.space_for_path(profiled.folders[name])
        assert knowledge.profile_path(space) == path
        assert path == spaces.state_dir() / knowledge.PROFILE_FILE.format(space=space.id)
    assert acme.read_text() == knowledge.profile_text(e, ids["acme"]) + "\n"
    assert "British" in acme.read_text() and "British" not in beta.read_text()
    assert "YAML" in beta.read_text() and "YAML" not in acme.read_text()
    assert "British" not in personal.read_text() and "YAML" not in personal.read_text()
    for company in (acme, beta):  # personal facts never reach a company profile
        assert "Keep reports short" not in company.read_text()
        assert "plain English" not in company.read_text()
    assert "Keep reports short" in personal.read_text()
    assert oct(os.stat(acme).st_mode & 0o777) == oct(0o600)


def test_write_profile_of_a_walled_project_writes_an_empty_sealed_file(profiled):
    e = profiled.engine
    nested = profiled.folders["acme"] / "walled"
    nested.mkdir()
    (nested / space_layout.MARKER).write_text(space_layout.marker_text("nested", "N"))
    inner = e.register(nested, "inner")["project_id"]
    path = knowledge.write_profile(e, inner)
    assert path == spaces.state_dir() / "profiles" / "_sealed.md"
    assert path == knowledge.profile_path(spaces.space_for_path(nested))
    assert path.read_text() == ""


@pytest.mark.parametrize("crosses", [True, False])
def test_profile_crossing_spaces_is_one_switch(profiled, monkeypatch, crosses):
    e, ids = profiled.engine, profiled.ids
    monkeypatch.setattr(knowledge, "PROFILE_CROSSES_SPACES", crosses)
    acme = knowledge.profile_text(e, ids["acme"])
    assert "British spelling" in acme and "YAML" not in acme
    assert ("Keep reports short" in acme) is crosses
    assert ("plain English" in acme) is crosses
    personal = knowledge.profile_text(e, ids["mine"])
    assert "Keep reports short" in personal and "British" not in personal


def _store(root):
    return root / ".project-memory" / "memory.sqlite"


def test_profile_reads_other_stores_read_only_and_never_migrates(profiled):
    e, ids, folders = profiled.engine, profiled.ids, profiled.folders
    mine = _store(folders["mine"])
    with closing(sqlite3.connect(mine, isolation_level=None)) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = (mine.stat().st_mtime_ns, mine.read_bytes())
    # Another project's store (mine) is read for loose's profile without being touched.
    assert "Keep reports short" in knowledge.profile_text(e, ids["loose"])
    assert (mine.stat().st_mtime_ns, mine.read_bytes()) == before
    # A store that is not at the current schema version is skipped, never upgraded.
    with closing(sqlite3.connect(mine, isolation_level=None)) as db:
        db.execute(
            "DELETE FROM schema_migrations "
            "WHERE version=(SELECT MAX(version) FROM schema_migrations)"
        )
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    old = mine.read_bytes()
    text = knowledge.profile_text(e, ids["loose"])
    assert "Keep reports short" not in text and "plain English" in text
    assert mine.read_bytes() == old


# --- fix round 1: every agent-run CLI command is scoped -----------------------------------


def _claim(project):
    return json.dumps({"client": "codex", "session_id": "x"})


def _cli_cases(memory):
    acme = memory.ids["acme"]
    event = {
        "source": "codex",
        "session_id": "x",
        "source_id": "cli-e",
        "role": "user",
        "body": "hi",
    }
    return {
        "claim-extraction": lambda p: ["claim-extraction", p, _claim(p)],
        "complete-extraction": lambda p: [
            "complete-extraction",
            p,
            json.dumps(_completion(memory, p)),
        ],
        "extraction-status": lambda p: ["extraction-status", p],
        "record": lambda p: ["record", p, json.dumps(event)],
        "knowledge": lambda p: [
            "knowledge",
            p,
            json.dumps(
                {"kind": "requirement", "title": "Use tabs", "source_event_ids": [_ev(memory, p)]}
            ),
        ],
        "decision": lambda p: [
            "decision",
            p,
            json.dumps({"title": "Use tabs", "source_event_ids": [_ev(memory, p)]}),
        ],
        "entity": lambda p: [
            "entity",
            p,
            json.dumps({"kind": "person", "name": "Ann", "source": "codex", "source_id": "ann"}),
        ],
        "status": lambda p: ["status", p],
        "backup": lambda p: ["backup", p],
        "publish": lambda p: ["publish", p],
        "graph": lambda p: ["graph", p],
        "verify-command": lambda p: ["verify-command", p],
        "bind": lambda p: ["bind", p, "--client", "codex", "--session", "s"],
        "reuse-preflight": lambda p: [
            "reuse-preflight",
            p,
            json.dumps(
                {
                    "client": "codex",
                    "session_id": "s",
                    "responsibilities": "Page value constant",
                    "shared_units": ["page.js"],
                    "consumers": ["page.js"],
                    "differences": "Nothing varies here",
                    "inspected_paths": [str(memory.folders["acme"] / "page.js")],
                }
            ),
        ],
        "search": lambda p: ["search", p, "hi"],
        "fetch": lambda p: ["fetch", p, "x"],
        "prepare": lambda p: [
            "prepare",
            p,
            json.dumps(
                {
                    "client": "codex",
                    "session_id": "s",
                    "turn_id": "t",
                    "prompt_revision": "r",
                    "prompt": "hi",
                }
            ),
        ],
    }, acme


def _completion(memory, project):
    """A real claimed batch for an in-space id; a placeholder for any other id."""
    value = {
        "client": "codex",
        "session_id": "x",
        "batch_id": "b",
        "lease_token": "l",
        "records": [],
        "entities": [],
        "relations": [],
        "reviewed_chunk_ids": [],
    }
    if project != memory.ids["acme"]:
        return value
    engine = Engine(memory.engine.registry_dir)
    _event(engine, project, "A chunk to extract from")
    claimed = engine.claim_extraction(project, "codex", "x")
    return dict(
        value,
        batch_id=claimed["batch_id"],
        lease_token=claimed["lease_token"],
        reviewed_chunk_ids=[chunk["chunk_id"] for chunk in claimed["chunks"]],
    )


def _ev(memory, project):
    # Evidence for an in-space write; a foreign id never reaches this (scoped engine refuses).
    engine = Engine(memory.engine.registry_dir)
    return _event(engine, project, "Use tabs") if project in memory.ids.values() else "x"


SCOPED = [
    "claim-extraction",
    "complete-extraction",
    "extraction-status",
    "record",
    "knowledge",
    "decision",
    "entity",
    "status",
    "backup",
    "publish",
    "graph",
    "verify-command",
    "bind",
    "reuse-preflight",
    "search",
    "fetch",
    "prepare",
]


@pytest.mark.parametrize("command", SCOPED)
def test_cli_command_treats_a_foreign_id_as_unknown(memory, monkeypatch, capsys, command):
    (memory.folders["acme"] / "page.js").write_text("x = 1\n")
    _event(memory.engine, memory.ids["beta"], "beta chunk body violet")
    cases, acme = _cli_cases(memory)
    monkeypatch.chdir(memory.folders["acme"])
    messages = []
    for project in (memory.ids["beta"], memory.ids["mine"], str(uuid.uuid4())):
        assert _cli(memory, *cases[command](project)) == 1
        captured = capsys.readouterr()
        assert captured.out == "" and "violet" not in captured.err
        messages.append(json.loads(captured.err))
    assert messages[0] == messages[1] == messages[2] == {"error": "ValueError", "message": UNKNOWN}
    if command == "prepare":
        engine = Engine(memory.engine.registry_dir)
        engine.prepare_prompt(acme, "codex", "s", "t0", "r", "hi")
    if command == "reuse-preflight":
        _prompt(Engine(memory.engine.registry_dir), memory.folders["acme"], "edit", session="s")
    code = _cli(memory, *cases[command](acme))
    captured = capsys.readouterr()
    if command == "graph" and code:  # the graph tool may be absent; never an unknown project
        assert json.loads(captured.err)["message"] != UNKNOWN
    else:
        assert code == 0, captured.err


def test_every_project_command_is_scoped_and_only_admin_ones_take_any_space():
    takes_project, overridable = set(), set()
    for name, sub in cli.parser()._subparsers._group_actions[0].choices.items():
        if any(a.dest == "project" for a in sub._actions):
            takes_project.add(name)
        if any("--any-space" in a.option_strings for a in sub._actions):
            overridable.add(name)
    assert not cli.SPACE_SCOPED_COMMANDS & cli.ADMIN_COMMANDS
    # register takes a root, not a project id; it is scoped so admit_root applies the space.
    no_project = {"projects", "register"}
    assert takes_project == (cli.SPACE_SCOPED_COMMANDS - no_project) | cli.ADMIN_COMMANDS
    assert "register" in cli.SPACE_SCOPED_COMMANDS
    assert overridable == cli.ADMIN_COMMANDS
    assert cli.ADMIN_COMMANDS == {
        "forget",
        "condense",
        "slim",
        "retire",
        "doctor",
        "import-history",
        "import-transcript",
        "import-export",
    }
    assert "resolve" in cli.SPACE_SCOPED_COMMANDS


# --- fix round 2: admin commands are scoped too; --any-space is the user's override ---------


@pytest.fixture
def admin(memory, tmp_path):
    """Personal holds a named person and a record; Acme-side files hold confidential text."""
    e, mine = memory.engine, memory.ids["mine"]
    event = _event(e, mine, "Pat Personal owns the secret garden plan")
    e.record_record(mine, "requirement", "secret garden plan", [event], "proposed")
    e.record_entity(mine, "person", "Pat Personal", "codex", "pat")
    e.record_entity(memory.ids["acme"], "person", "Pat Personal", "codex", "pat")  # in-space
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "uuid": "a",
                "sessionId": "s",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "ACME CONFIDENTIAL"}],
                },
            }
        )
        + "\n"
    )
    export = tmp_path / "export.json"
    export.write_text(json.dumps([{"id": "m", "text": "ACME CONFIDENTIAL export"}]))
    memory.transcript, memory.export = transcript, export
    return memory


def _admin_args(memory, command, project):
    return {
        "forget": ["forget", project, "Pat Personal"],
        "condense": ["condense", project],
        "slim": ["slim", project],
        "retire": ["retire", project],
        # The doctor's exit code follows its health checks; one that passes in a test HOME.
        "doctor": ["doctor", project, "--check", "rule_budget", "--no-network"],
        "import-history": ["import-history", project],
        "import-transcript": [
            "import-transcript",
            project,
            str(memory.transcript),
            "--source",
            "claude-code",
        ],
        "import-export": ["import-export", project, str(memory.export), "--source", "selected"],
    }[command]


def _store_text(memory, name):
    with closing(sqlite3.connect(_store(memory.folders[name]))) as db:
        return json.dumps(
            [
                list(row)
                for table in ("events", "records", "entities")
                for row in db.execute(f"SELECT * FROM {table}")
            ]
        )


@pytest.mark.parametrize("command", sorted(cli.ADMIN_COMMANDS))
def test_admin_command_is_scoped_unless_the_user_passes_any_space(
    admin, monkeypatch, capsys, command
):
    monkeypatch.chdir(admin.folders["acme"])
    before = _store_text(admin, "mine")
    for project in (admin.ids["mine"], admin.ids["beta"], str(uuid.uuid4())):
        assert _cli(admin, *_admin_args(admin, command, project)) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert json.loads(captured.err) == {"error": "ValueError", "message": UNKNOWN}
    assert _store_text(admin, "mine") == before  # nothing read into output, nothing written
    # The user's explicit override reaches another space's store, flag before or after.
    for args in (
        ["--any-space", *_admin_args(admin, command, admin.ids["mine"])],
        [*_admin_args(admin, command, admin.ids["mine"]), "--any-space"],
    ):
        assert _cli(admin, *args) == 0, capsys.readouterr().err
        capsys.readouterr()
    # An in-space id needs no flag.
    assert _cli(admin, *_admin_args(admin, command, admin.ids["acme"])) == 0
    capsys.readouterr()


def test_forget_yes_refuses_a_foreign_id_without_any_space(admin, monkeypatch, capsys):
    monkeypatch.chdir(admin.folders["acme"])
    args = ["forget", admin.ids["mine"], "Pat Personal", "--yes"]
    assert _cli(admin, *args) == 1
    assert json.loads(capsys.readouterr().err)["message"] == UNKNOWN
    assert _people(admin, "mine") == ["Pat Personal"]
    assert _cli(admin, *args, "--any-space") in (0, 2)
    assert _people(admin, "mine") == []


def _people(memory, name):
    with closing(sqlite3.connect(_store(memory.folders[name]))) as db:
        return [row[0] for row in db.execute("SELECT name FROM entities WHERE kind='person'")]


@pytest.mark.parametrize(
    "args",
    [
        ["--any-space", "search", "p", "q"],
        ["search", "p", "q", "--any-space"],
        ["--any-space", "status", "p"],
        ["--any-space", "projects"],
        ["--any-space", "hook", "--client", "codex"],
    ],
)
def test_any_space_is_an_argparse_error_outside_admin_commands(memory, capsys, args):
    with pytest.raises(SystemExit) as caught:
        _cli(memory, *args)
    assert caught.value.code == 2
    assert "--any-space" in capsys.readouterr().err


def test_hooks_never_need_a_cross_space_admin_call(memory, monkeypatch):
    """Hooks import and condense through the engine, inside the session's own space."""

    seen = []
    real_history, real_maintain = imports.import_history, maintenance.maintain_context

    def history(engine, project, *args, **kwargs):
        seen.append((engine.space.id, project))
        return real_history(engine, project, *args, **kwargs)

    def maintain(engine, project, *args, **kwargs):
        seen.append((engine.space.id, project))
        return real_maintain(engine, project, *args, **kwargs)

    monkeypatch.setattr("project_context.hooks.import_history", history)
    monkeypatch.setattr(maintenance, "maintain_context", maintain)
    root = memory.folders["acme"]
    for event in ("SessionStart", "UserPromptSubmit", "Stop"):
        handle_hook(
            memory.engine,
            "codex",
            {"hook_event_name": event, "session_id": "h", "cwd": str(root), "prompt": "hi"},
        )
    assert seen and set(seen) == {("acme", memory.ids["acme"])}


def test_receipt_gate_cli_call_works_inside_the_sessions_own_space(memory, monkeypatch, capsys):
    root = memory.folders["acme"]
    (root / "page.js").write_text("x = 1\n")
    engine = Engine(memory.engine.registry_dir)
    _prompt(engine, root, "edit page", session="gate")
    write = {
        "hook_event_name": "PreToolUse",
        "session_id": "gate",
        "cwd": str(root),
        "tool_name": "Write",
        "tool_input": {"file_path": str(root / "page.js"), "content": "x = 2\n"},
    }
    denied = handle_hook(engine, "codex", write)
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "reuse-preflight" in denied["hookSpecificOutput"]["permissionDecisionReason"]
    monkeypatch.chdir(root)
    value = {
        "client": "codex",
        "session_id": "gate",
        "responsibilities": "Page value constant",
        "shared_units": ["page.js"],
        "consumers": ["page.js"],
        "differences": "Nothing varies here",
        "inspected_paths": [str(root / "page.js")],
    }
    assert _cli(memory, "reuse-preflight", memory.ids["acme"], json.dumps(value)) == 0
    assert json.loads(capsys.readouterr().out)["receipt_id"]
    assert handle_hook(Engine(memory.engine.registry_dir), "codex", write) == {}


def _git(*args, cwd):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def test_linked_worktree_whose_main_checkout_is_in_another_space_is_refused(engine, work_spaces):
    main = work_spaces.beta / "main"
    main.mkdir()
    _git("init", "-q", cwd=main)
    (main / "a.txt").write_text("a\n")
    _git("add", "a.txt", cwd=main)
    _git("commit", "-qm", "init", cwd=main)
    linked = work_spaces.acme / "linked"
    _git("worktree", "add", "-q", str(linked), cwd=main)
    engine.space = spaces.space_for_path(linked)
    assert engine.space.id == "acme"
    with pytest.raises(ValueError, match="outside the active space"):
        engine.register(linked)
    assert not (main / ".project-memory").exists() and not (main / ".gitignore").exists()
    assert Identity.projects(engine) == []
    engine.space = spaces.space_for_path(main)
    assert engine.register(main)["root"] == str(main.resolve())  # its own space may enroll it


def test_one_hook_call_surveys_the_work_root_at_most_twice(memory, monkeypatch):
    calls = []
    real = space_layout.survey

    def counting(root):
        calls.append(root)
        return real(root)

    monkeypatch.setattr(space_layout, "survey", counting)
    _event(memory.engine, memory.ids["acme"], "violet acme")
    for prompt in ("first violet", "second violet in project acme-app"):
        calls.clear()
        _prompt(memory.engine, memory.folders["acme"], prompt, session="survey")
        assert 1 <= len(calls) <= 2, len(calls)
