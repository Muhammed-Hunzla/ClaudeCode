"""Tool events are stored as compact summaries, never whole file contents or full output."""

import json

from project_context import ingest
from project_context.hooks import handle_hook

FAKE_SECRET = "ghp_" + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7d"
AWS = "AKIA" + "Q7ZK3MNB8YVHT2LP"


def _post_tool(engine, project, tool, tool_input, response):
    handle_hook(
        engine,
        "claude-code",
        {
            "hook_event_name": "PostToolUse",
            "session_id": "s",
            "project_ref": project,
            "tool_name": tool,
            "tool_input": tool_input,
            "tool_response": response,
        },
    )
    with engine.connect(project) as db:
        return [dict(row) for row in db.execute("SELECT * FROM events WHERE role='tool'")]


def _files_contain(engine, project, needle: bytes) -> list[str]:
    memory = engine.project_root(project) / ".project-memory"
    return [p.name for p in memory.rglob("*") if p.is_file() and needle in p.read_bytes()]


def test_edit_response_with_whole_file_is_stored_as_paths_only(store):
    e, p = store
    whole = "WHOLE_FILE_LINE\n" * 4000
    response = {
        "filePath": "/repo/src/app.py",
        "oldString": "a",
        "newString": "NEW_TEXT",
        "originalFile": whole,
        "structuredPatch": [{"lines": ["-a", "+NEW_TEXT"]}],
    }
    (row,) = _post_tool(e, p, "Edit", {"file_path": "/repo/src/app.py"}, response)
    assert row["body"] == "Changed files (paths only): /repo/src/app.py"
    assert _files_contain(e, p, b"WHOLE_FILE_LINE") == []
    assert _files_contain(e, p, b"NEW_TEXT") == []


def test_long_shell_output_keeps_command_status_and_capped_result(store):
    e, p = store
    stdout = "first line of output\n" + "x" * 100_000 + "\nLAST_LINE_MARK"
    response = {"stdout": stdout, "stderr": "", "exit_code": 1}
    (row,) = _post_tool(e, p, "Bash", {"command": "pytest -q tests"}, response)
    body = row["body"]
    lines = body.splitlines()
    assert lines[:3] == ["Tool: Bash", "Command: pytest -q tests", "Status: exit 1"]
    assert lines[3].startswith("Result: first line of output")
    assert "more bytes not stored by project-context" in body
    assert "LAST_LINE_MARK" not in body
    assert len(body.encode()) < ingest.TOOL_RESULT_CAP + 200
    assert _files_contain(e, p, b"LAST_LINE_MARK") == []


def test_read_response_keeps_path_and_only_the_head_of_the_file(store):
    e, p = store
    content = "HEAD_OF_FILE\n" + "y" * 50_000 + "TAIL_OF_FILE"
    response = {"type": "text", "file": {"filePath": "/repo/README.md", "content": content}}
    (row,) = _post_tool(e, p, "Read", {"file_path": "/repo/README.md"}, response)
    assert row["body"].startswith("Tool: Read\nPaths: /repo/README.md\nResult: HEAD_OF_FILE")
    assert "TAIL_OF_FILE" not in row["body"]


def test_error_flag_and_metadata_tool_name_are_kept(store):
    e, p = store
    (row,) = _post_tool(e, p, "WebFetch", {"url": "https://x"}, {"is_error": True, "error": "404"})
    assert row["body"] == "Tool: WebFetch\nStatus: error\nResult: 404"
    assert json.loads(row["metadata"])["metadata"]["tool_name"] == "WebFetch"


def test_secret_across_the_cut_is_redacted_before_cutting():
    text = "a" * (ingest.TOOL_RESULT_CAP - 10) + " token " + FAKE_SECRET + " tail"
    capped = ingest.capped_bytes(text)
    assert FAKE_SECRET[:8] not in capped
    assert len(capped.encode()) <= ingest.TOOL_RESULT_CAP + 80


def test_cut_never_lands_inside_a_redaction_marker():
    for pad in range(ingest.TOOL_RESULT_CAP - 30, ingest.TOOL_RESULT_CAP + 5):
        capped = ingest.capped_bytes("z" * pad + "[REDACTED:token]" + "w" * 50)
        head = capped.split("\n[... ")[0]
        assert len(head.encode()) <= ingest.TOOL_RESULT_CAP
        assert "[RED" not in head.replace("[REDACTED:token]", "")


def test_capped_bytes_never_splits_a_character():
    capped = ingest.capped_bytes("é" * 5000)
    capped.encode("utf-8", errors="strict")
    assert "�" not in capped


def test_unredactable_secret_in_tool_output_is_still_quarantined(store, monkeypatch):
    e, p = store
    monkeypatch.setattr(ingest, "redact_secrets", lambda text: text)
    output = "x" * 5000 + f" deploy key {AWS} "
    (row,) = _post_tool(e, p, "Bash", {"command": "env"}, {"stdout": output})
    assert row["quarantined"] == 1
    assert row["body"].startswith("[QUARANTINED")
    assert _files_contain(e, p, AWS.encode()) == []


def test_non_write_tool_without_response_records_nothing(store):
    e, p = store
    assert _post_tool(e, p, "Bash", {"command": "ls"}, None) == []


def test_summary_of_a_summary_is_never_shorter():
    once = ingest.tool_summary("Bash", {}, "Tool: Bash\nResult: ok")
    assert len(once) >= len("Tool: Bash\nResult: ok")
