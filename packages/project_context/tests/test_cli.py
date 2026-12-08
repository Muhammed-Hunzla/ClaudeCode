import json

from project_context import cli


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
