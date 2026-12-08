from project_context.engine import Engine


def test_stop_maintenance_retries_failed_map_and_keeps_evidence(tmp_path, monkeypatch):
    from project_context.maintenance import maintain_context

    e = Engine(tmp_path / "reg")
    root = tmp_path / "p"
    root.mkdir()
    pid = e.register(root)["project_id"]
    e.record_event(
        pid,
        {
            "source": "test",
            "source_id": "1",
            "role": "user",
            "body": "header approved",
            "session_id": "s",
        },
    )

    def fail(*args, **kwargs):
        raise OSError("synthetic graph failure")

    monkeypatch.setattr("project_context.context_graph.refresh_context_graph", fail)
    assert maintain_context(e, pid)["status"] == "pending"
    assert e.search_context(pid, "header")["evidence"]
    monkeypatch.setattr(
        "project_context.context_graph.refresh_context_graph",
        lambda *args, **kwargs: {
            "revision": str(e.get_project_status(pid)["revision"]),
            "validated": True,
        },
    )
    assert maintain_context(e, pid)["status"] == "complete"
    with e.connect(pid) as db:
        assert (
            db.execute("SELECT status FROM jobs WHERE kind='context_graph'").fetchone()[0]
            == "complete"
        )
