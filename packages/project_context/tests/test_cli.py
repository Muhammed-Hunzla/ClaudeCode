import json
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from project_context import cli, health
from project_context.engine import Engine


def test_cli_registration_and_status(tmp_path, capsys):
    root = tmp_path / "project"
    root.mkdir()
    common = ["--registry", str(tmp_path / "registry")]
    assert cli.main(common + ["register", str(root)]) == 0
    project = json.loads(capsys.readouterr().out)["project_id"]
    assert cli.main(common + ["status", project]) == 0
    assert json.loads(capsys.readouterr().out)["events"] == 0


def test_hook_failure_is_visible(tmp_path, capsys, monkeypatch):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("{broken"))
    assert cli.main(["--registry", str(tmp_path), "hook", "--client", "codex"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert "unavailable" in result["hookSpecificOutput"]["additionalContext"]


def test_cli_prepare_and_search_filters(tmp_path, capsys):
    root = tmp_path / "p"
    root.mkdir()
    common = ["--registry", str(tmp_path / "reg")]
    cli.main(common + ["register", str(root)])
    pid = json.loads(capsys.readouterr().out)["project_id"]
    cli.main(
        common
        + [
            "record",
            pid,
            json.dumps(
                {
                    "source": "test",
                    "source_id": "1",
                    "body": "Header is violet",
                    "role": "user",
                    "session_id": "s",
                }
            ),
        ]
    )
    capsys.readouterr()
    assert (
        cli.main(
            common
            + [
                "prepare",
                pid,
                json.dumps(
                    {
                        "client": "codex",
                        "session_id": "s",
                        "turn_id": "t",
                        "prompt_revision": "1",
                        "prompt": "header",
                    }
                ),
            ]
        )
        == 0
    )
    assert "violet" in capsys.readouterr().out
    assert cli.main(common + ["search", pid, "header", "--filters", '{"source":"missing"}']) == 0
    assert json.loads(capsys.readouterr().out)["evidence"] == []


def _failing_hook(monkeypatch, capsys, tmp_path, event):
    import io
    import sqlite3

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("project_context.hooks.handle_hook", locked)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"hook_event_name": event})))
    assert cli.main(["--registry", str(tmp_path), "hook", "--client", "claude-code"]) == 0
    return json.loads(capsys.readouterr().out)


def test_hook_failure_reports_the_real_context_event(tmp_path, capsys, monkeypatch):
    result = _failing_hook(monkeypatch, capsys, tmp_path, "SessionStart")
    assert result["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "unavailable" in result["hookSpecificOutput"]["additionalContext"]


def test_tool_and_stop_hook_failures_use_a_visible_system_message(tmp_path, capsys, monkeypatch):
    for event in ("PreToolUse", "PostToolUse", "Stop"):
        result = _failing_hook(monkeypatch, capsys, tmp_path, event)
        assert "hookSpecificOutput" not in result
        assert "unavailable" in result["systemMessage"]


def test_rules_budget_cli_reports_and_fails_over_the_limit(tmp_path, capsys):
    from project_context import rules_budget

    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "a.md").write_text("x" * 100)
    assert cli.main(["rules-budget", "--paths", str(rules)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["total"], result["status"]) == (100, "ok")
    assert cli.main(["rules-budget", "--paths", str(rules), "--text"]) == 0
    assert capsys.readouterr().out == ""
    (rules / "b.md").write_bytes(b"x" * rules_budget.FAIL_BYTES)
    assert cli.main(["rules-budget", "--paths", str(rules), "--text"]) == 1
    assert capsys.readouterr().out.startswith("[RULES]")


def test_rules_budget_cli_defaults_to_the_claude_rules_dir(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "r.md").write_text("abc")
    assert cli.main(["rules-budget"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 3


def test_changelog_check_cli(tmp_path, capsys):
    path = tmp_path / "CHANGELOG.md"
    path.write_text("## [Unreleased]\n- [cli] Good entry.\n")
    assert cli.main(["changelog-check", str(path), "--text"]) == 0
    assert capsys.readouterr().out == ""
    path.write_text("## [Unreleased]\n- Bad entry.\n")
    assert cli.main(["changelog-check", str(path), "--text"]) == 1
    assert capsys.readouterr().out.startswith("[DOCS] CHANGELOG line 2:")
    assert cli.main(["changelog-check", str(path)]) == 1
    assert json.loads(capsys.readouterr().out)["problems"]


def test_doctor_keeps_project_fields_and_adds_health(tmp_path, health_home, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    # The default registry (the one the session card reads) writes the shared status file.
    project = Engine().register(root)["project_id"]
    code = cli.main(["doctor", project, "--check", "rule_budget", "--no-network"])
    out = json.loads(capsys.readouterr().out)
    for key in ("project_id", "root", "revision", "events", "integrity_check", "context_router"):
        assert key in out
    assert out["integrity_check"] == "ok"
    assert [check["name"] for check in out["health"]["checks"]] == ["rule_budget"]
    assert code == 0 and Path(out["health"]["status_path"]).is_file()


def test_doctor_with_another_registry_checks_only_its_stores(fts_projects, tmp_path, capsys):
    """A scratch registry never reads the default registry's stores or writes health.json."""
    root = tmp_path / "scratch-proj"
    root.mkdir()
    registry = tmp_path / "scratch-registry"
    project = Engine(registry).register(root)["project_id"]
    code = cli.main(["--registry", str(registry), "doctor", project, "--check", "records_index"])
    out = json.loads(capsys.readouterr().out)
    # The default registry's two stores are out of step; the scratch one is not.
    assert code == 0 and out["health"]["checks"][0]["ok"] is True
    assert out["health"]["status_path"] is None
    assert not health.status_path().exists()
    assert cli.main(["doctor", "--check", "records_index"]) == 1  # the default one does fail
    capsys.readouterr()


def test_doctor_rejects_unknown_check_before_repairing(fts_projects, capsys):
    one, _ = fts_projects
    assert cli.main(["doctor", one, "--repair", "--check", "nope"]) == 1
    assert capsys.readouterr().out == ""
    assert _orphans(one) == 1


def test_doctor_repair_says_why_a_broken_store_is_not_repaired(fts_projects, monkeypatch, capsys):
    from project_context import storage

    one, _ = fts_projects

    def fail(*args, **kwargs):
        raise storage.MigrationError("upgrade failed")

    monkeypatch.setattr(Engine, "get_project_status", fail)
    cli.main(["doctor", one, "--repair", "--check", "rule_budget"])
    out = json.loads(capsys.readouterr().out)
    assert out["store_error"] == "upgrade failed"
    assert out["records_index"]["repaired"] is False
    assert "store_error" in out["records_index"]["reason"]


def test_doctor_repair_notes_an_index_still_out_of_step(fts_projects, monkeypatch, capsys):
    from project_context import storage

    one, _ = fts_projects
    monkeypatch.setattr(storage, "rebuild_records_fts", lambda db: None)
    cli.main(["doctor", one, "--repair", "--check", "rule_budget"])
    state = json.loads(capsys.readouterr().out)["records_index"]
    assert state["repaired"] is True and state["in_step"] is False
    assert "still out of step" in state["note"]


def test_doctor_without_project_runs_health_only(health_home, capsys):
    code = cli.main(["doctor", "--check", "hooks_registered"])
    out = json.loads(capsys.readouterr().out)
    assert set(out) == {"health"} and code == 1  # no installer journal in a fresh HOME


def test_doctor_rejects_unknown_check(health_home, capsys):
    assert cli.main(["doctor", "--check", "nope"]) == 1
    assert "Unknown health check" in capsys.readouterr().err


def test_selftest_exit_code_follows_result(monkeypatch, capsys):
    from project_context import selftest

    monkeypatch.setattr(selftest, "run", lambda: {"ok": False, "cases": []})
    assert cli.main(["selftest"]) == 1
    monkeypatch.setattr(selftest, "run", lambda: {"ok": True, "cases": []})
    assert cli.main(["selftest"]) == 0


def test_doctor_runs_without_a_time_limit(health_home, monkeypatch, capsys):
    """Every monotonic reading jumps an hour: any finite deadline would skip checks."""
    clock = iter(range(0, 10**9, 3600))
    fake_time = SimpleNamespace(
        **{name: getattr(time, name) for name in dir(time) if not name.startswith("_")}
    )
    fake_time.monotonic = lambda: float(next(clock))
    monkeypatch.setattr(health, "time", fake_time)
    seen = []
    real_run = health.run

    def spy(*args, **kwargs):
        seen.append(kwargs.get("deadline", "default"))
        return real_run(*args, **kwargs)

    monkeypatch.setattr(health, "run", spy)
    cli.main(["doctor", "--no-network"])
    out = json.loads(capsys.readouterr().out)
    assert seen == [None]
    assert len(out["health"]["checks"]) == len(health.CHECKS)
    assert all(check["detail"] != health.DEADLINE_SKIPPED for check in out["health"]["checks"])


def test_plain_doctor_refreshes_every_index_without_the_prompt_cap(
    tmp_path, health_home, monkeypatch, capsys
):
    """Final fix C7: the LaunchAgent's plain `doctor` indexes graphs the prompt path defers."""
    from project_context import retrieval

    root = tmp_path / "proj"
    root.mkdir()
    project = Engine().register(root)["project_id"]
    calls = []

    def refresh(engine, project_id, max_graph_bytes=None):
        calls.append((project_id, max_graph_bytes))
        return ["code graph index stale: OSError"]

    monkeypatch.setattr(retrieval, "refresh_indexes", refresh)
    monkeypatch.chdir(root)  # the doctor's space is its folder's
    cli.main(["doctor", "--no-network"])
    out = json.loads(capsys.readouterr().out)
    assert calls == [(project, None)]
    assert out["index_refresh"] == {project: ["code graph index stale: OSError"]}
    cli.main(["doctor", "--check", "rule_budget", "--no-network"])  # a targeted check: no refresh
    assert len(calls) == 1


def test_doctor_no_network_skips_without_failing(health_home, capsys):
    assert cli.main(["doctor", "--check", "mcp_reachable", "--no-network"]) == 0
    out = json.loads(capsys.readouterr().out)
    [check] = out["health"]["checks"]
    assert check["skipped"] is True and check["detail"] == health.SKIPPED
    assert out["health"]["ok"] is True


def _orphan_fts_row(project: str) -> None:
    with closing(Engine().connect(project)) as db, db:
        db.execute("INSERT INTO records_fts(record_id,title,body) VALUES('ghost','t','b')")


def _orphans(project: str) -> int:
    from project_context.storage import RECORDS_FTS_ORPHANS

    with closing(Engine().connect(project)) as db:
        return int(db.execute(RECORDS_FTS_ORPHANS).fetchone()[0])


@pytest.fixture
def fts_projects(tmp_path, health_home):
    ids = []
    for name in ("one", "two"):
        root = tmp_path / name
        root.mkdir()
        ids.append(Engine().register(root)["project_id"])
        _orphan_fts_row(ids[-1])
    return ids


def test_doctor_offers_records_index_repair_without_writing(fts_projects, capsys):
    one, _ = fts_projects
    assert cli.main(["doctor", one, "--check", "records_index"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["health"]["checks"][0]["ok"] is False
    assert out["records_index"] == {
        "in_step": False,
        "repaired": False,
        "fix": f"project-context doctor {one} --repair",
    }
    assert _orphans(one) == 1


def test_doctor_repair_rebuilds_only_the_named_project(fts_projects, capsys):
    one, two = fts_projects
    cli.main(["doctor", one, "--check", "records_index", "--repair"])
    out = json.loads(capsys.readouterr().out)
    assert out["records_index"] == {"in_step": True, "repaired": True}
    assert _orphans(one) == 0 and _orphans(two) == 1
    # A store already in step is left alone.
    cli.main(["doctor", one, "--check", "rule_budget", "--repair"])
    assert json.loads(capsys.readouterr().out)["records_index"] == {
        "in_step": True,
        "repaired": False,
    }


def test_doctor_repair_needs_a_project(health_home, capsys):
    assert cli.main(["doctor", "--repair"]) == 1
    assert "--repair needs a project" in capsys.readouterr().err


def test_doctor_repair_keeps_rebuilt_records_searchable(fts_projects):
    from project_context import storage

    one, _ = fts_projects
    with closing(Engine().connect(one)) as db, db:
        db.execute(
            "INSERT INTO records(record_id,kind,title,body,status,source_event_ids) "
            "VALUES('r1','finding','violet','violet body','proposed','[]')"
        )
        db.execute("DELETE FROM records_fts WHERE record_id='r1'")
    with closing(Engine().connect(one)) as db:
        assert db.execute(storage.RECORDS_FTS_MISSING).fetchone()[0] == 1
    assert cli.main(["doctor", one, "--check", "rule_budget", "--repair"]) == 0
    with closing(Engine().connect(one)) as db:
        hits = db.execute("SELECT record_id FROM records_fts WHERE records_fts MATCH 'violet'")
        assert [row[0] for row in hits] == ["r1"]
        assert db.execute(storage.RECORDS_FTS_MISSING).fetchone()[0] == 0
