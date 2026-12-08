import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from project_context.engine import Engine
from project_context.routing import MARKER, publish_context, select_routes


def test_corrupt_router_recovers(tmp_path):
    e = Engine(tmp_path / "registry")
    root = tmp_path / "p"
    root.mkdir()
    pid = e.register(root)["project_id"]
    e.record_event(
        pid,
        {
            "source": "test",
            "source_id": "1",
            "body": "menu header",
            "role": "user",
            "session_id": "s",
        },
    )
    publish_context(e, pid)
    (root / ".project-memory/context/index.md").write_text("broken")
    assert select_routes(e, pid, "menu")["topic_ids"] == ["navigation"]


def test_publish_keeps_bounded_revisions_and_valid_links(tmp_path):
    e = Engine(tmp_path / "reg")
    root = tmp_path / "p"
    root.mkdir()
    pid = e.register(root)["project_id"]

    def write(i):
        e.record_event(
            pid,
            {
                "source": "test",
                "source_id": str(i),
                "body": "menu",
                "role": "user",
                "session_id": "s",
            },
        )
        publish_context(e, pid)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(write, range(8)))
    text = (root / ".project-memory/context/index.md").read_text()
    manifest = json.loads(text.split(MARKER)[1].split("\n-->")[0])
    assert int(manifest["revision"]) == e.get_project_status(pid)["revision"]
    assert len(list((root / ".project-memory/context/wiki").iterdir())) <= 2
    assert all((root / ".project-memory/context" / r["path"]).is_file() for r in manifest["routes"])


def test_same_name_people_have_separate_graph_pages(tmp_path):
    e = Engine(tmp_path / "reg")
    root = tmp_path / "p"
    root.mkdir()
    pid = e.register(root)["project_id"]
    first = e.record_entity(pid, "person", "Alex", "slack", "one")
    second = e.record_entity(pid, "person", "Alex", "teams", "two")
    publish_context(e, pid)
    pages = list((root / ".project-memory/context/wiki").rglob("entity-*.md"))
    assert len(pages) == 2
    combined = "".join(p.read_text() for p in pages)
    assert first["entity_id"] in combined and second["entity_id"] in combined


def test_stale_graph_keeps_its_source_pages(tmp_path):
    from project_context.context_graph import refresh_context_graph

    e = Engine(tmp_path / "reg")
    root = tmp_path / "p"
    root.mkdir()
    pid = e.register(root)["project_id"]
    graph = refresh_context_graph(e, pid)
    data = json.loads(Path(graph["path"]).read_text())
    for i in range(3):
        e.record_event(
            pid,
            {
                "source": "test",
                "source_id": str(i),
                "role": "user",
                "body": "header",
                "session_id": "s",
            },
        )
        publish_context(e, pid)
    assert all(
        (root / ".project-memory/context" / n["filePath"]).exists()
        for n in data["nodes"]
        if n.get("filePath")
    )


def test_context_graph_refuses_code_graph_symlink(tmp_path):
    import pytest

    from project_context.context_graph import refresh_context_graph

    e = Engine(tmp_path / "reg")
    root = tmp_path / "p"
    root.mkdir()
    pid = e.register(root)["project_id"]
    publish_context(e, pid)
    code = root / ".ua"
    code.mkdir()
    (code / "knowledge-graph.json").write_text("code-original")
    (root / ".project-memory/context/.ua").symlink_to(code, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        refresh_context_graph(e, pid)
    assert (code / "knowledge-graph.json").read_text() == "code-original"


def test_main_router_stays_small_with_many_records(tmp_path):
    e = Engine(tmp_path / "reg")
    root = tmp_path / "p"
    root.mkdir()
    pid = e.register(root)["project_id"]
    event = e.record_event(
        pid,
        {
            "source": "test",
            "source_id": "1",
            "role": "user",
            "body": "navigation header approved",
            "session_id": "s",
        },
    )
    for i in range(100):
        e.record_decision(pid, f"Navigation decision {i}", [event["event_id"]])
    publish_context(e, pid)
    assert (root / ".project-memory/context/index.md").stat().st_size < 4000
    assert select_routes(e, pid, "header")["event_ids"]
