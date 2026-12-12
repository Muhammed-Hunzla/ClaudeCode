import pytest

from project_context.engine import Engine


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    e = Engine(tmp_path / "registry")
    return e, e.register(root)["project_id"]


class Pages:
    name = "fixture"
    calls = 0

    def fetch_page(self, cursor, scopes):
        self.calls += 1
        from project_context.connectors import SourcePage

        if cursor is None:
            return SourcePage(
                events=[
                    {
                        "source_id": "m1",
                        "session_id": "channel",
                        "scope": "selected",
                        "body": "Header approved",
                        "role": "user",
                    },
                    {"source_id": "m2", "scope": "private", "body": "Do not import"},
                ],
                next_cursor="page2",
                done=False,
            )
        return SourcePage(
            events=[
                {"source_id": "m1", "session_id": "channel", "scope": "selected", "deleted": True}
            ],
            next_cursor="done",
            done=True,
        )


def test_selected_source_replay_and_remote_delete_retains_evidence(project):
    from project_context.connectors import sync_source

    e, p = project
    source = Pages()
    first = sync_source(e, p, source, ["selected"], max_pages=1)
    assert first["cursor"] == "page2"
    assert e.get_project_status(p)["events"] == 1
    result = sync_source(e, p, source, ["selected"])
    assert result["status"] == "complete"
    with e.connect(p) as db:
        row = db.execute("SELECT body,source_status FROM events").fetchone()
        assert row["body"] == "Header approved" and row["source_status"] == "deleted_remotely"
    assert source.calls == 2


def test_capture_crash_replay_cursor_is_safe(project):
    from project_context.connectors import sync_source

    e, p = project

    class Broken(Pages):
        def fetch_page(self, cursor, scopes):
            raise OSError("offline")

    result = sync_source(e, p, Broken(), ["selected"])
    assert result["status"] == "retry_pending"
    with e.connect(p) as db:
        assert db.execute("SELECT attempts FROM jobs").fetchone()[0] == 1
        assert db.execute("SELECT cursor FROM sync_state").fetchone()[0] is None
    assert sync_source(e, p, Pages(), ["selected"])["status"] == "complete"


def test_processing_disabled_zero_calls_budget_and_idempotency(project):
    from project_context.processing import configure_processing, process_pending

    e, p = project
    receipt = e.record_event(
        p, {"source": "fixture", "source_id": "m1", "role": "user", "body": "Use shared header"}
    )

    class Provider:
        name = "fake"
        calls = 0

        def extract(self, evidence):
            self.calls += 1
            return {
                "records": [
                    {
                        "kind": "decision",
                        "title": "Shared header",
                        "source_event_ids": [evidence[0]["event_id"]],
                    }
                ],
                "cost_microunits": 3,
            }

    provider = Provider()
    assert process_pending(e, p, provider)["status"] == "disabled"
    assert provider.calls == 0
    configure_processing(
        e, p, enabled=True, provider="fake", budget_microunits=10, max_batch_cost_microunits=5
    )
    assert process_pending(e, p, provider)["status"] == "complete"
    assert provider.calls == 1
    assert process_pending(e, p, provider)["status"] == "no_pending"
    with e.connect(p) as db:
        row = db.execute("SELECT status,source_event_ids FROM records").fetchone()
        assert row["status"] == "proposed" and receipt["event_id"] in row["source_event_ids"]
    e.record_event(p, {"source": "fixture", "source_id": "m2", "body": "New work"})
    configure_processing(
        e, p, enabled=True, provider="fake", budget_microunits=3, max_batch_cost_microunits=5
    )
    assert process_pending(e, p, provider)["status"] == "budget_exhausted"
    assert provider.calls == 1


def test_processing_rejects_provider_evidence_invention(project):
    from project_context.processing import configure_processing, process_pending

    e, p = project
    e.record_event(p, {"source": "fixture", "source_id": "m1", "body": "Some work"})

    class Inventor:
        name = "fake"

        def extract(self, evidence):
            return {
                "records": [
                    {
                        "kind": "decision",
                        "title": "Invented",
                        "source_event_ids": ["outside-project"],
                    }
                ],
                "cost_microunits": 1,
            }

    configure_processing(
        e, p, enabled=True, provider="fake", budget_microunits=10, max_batch_cost_microunits=5
    )
    result = process_pending(e, p, Inventor())
    assert result["status"] == "rejected"
    assert e.get_project_status(p)["records"] == 0


def test_source_poll_continues_after_previous_complete_cursor(project):
    from project_context.connectors import SourcePage, sync_source

    e, p = project

    class Changes:
        name = "changes"

        def fetch_page(self, cursor, scopes):
            identifier = "one" if cursor is None else "two"
            return SourcePage(
                events=[{"source_id": identifier, "scope": "selected", "body": identifier}],
                next_cursor=identifier,
                done=True,
            )

    sync_source(e, p, Changes(), ["selected"])
    sync_source(e, p, Changes(), ["selected"])
    assert e.get_project_status(p)["events"] == 2


def test_provider_failure_reservation_prevents_duplicate_paid_retry(project):
    from project_context.processing import configure_processing, process_pending

    e, p = project
    e.record_event(p, {"source": "fixture", "source_id": "m", "body": "Work"})

    class Offline:
        name = "fake"
        calls = 0

        def extract(self, evidence):
            self.calls += 1
            raise OSError("Provider disconnected")

    provider = Offline()
    configure_processing(
        e, p, enabled=True, provider="fake", budget_microunits=10, max_batch_cost_microunits=5
    )
    assert process_pending(e, p, provider)["status"] == "rejected"
    assert process_pending(e, p, provider)["status"] == "retry_requires_review"
    assert provider.calls == 1


def test_processing_never_marks_truncated_evidence_processed(project):
    from project_context.processing import configure_processing, process_pending

    e, p = project
    small = e.record_event(p, {"source": "fixture", "source_id": "s", "body": "short fact"})
    large = e.record_event(p, {"source": "fixture", "source_id": "l", "body": "x" * 5000})

    class Provider:
        name = "fake"

        def __init__(self):
            self.seen = []

        def extract(self, evidence):
            self.seen.append([(item["event_id"], item.get("truncated")) for item in evidence])
            return {"records": [], "cost_microunits": 0}

    provider = Provider()
    configure_processing(
        e, p, enabled=True, provider="fake", budget_microunits=100, max_batch_cost_microunits=1
    )
    first = process_pending(e, p, provider, budget_tokens=1000)
    assert first["status"] == "complete"
    assert provider.seen[0] == [(small["event_id"], False)]
    # The oversized event is skipped explicitly instead of being sent partially
    # or blocking the queue forever.
    second = process_pending(e, p, provider, budget_tokens=1000)
    assert second["status"] == "insufficient_budget"
    assert second["skipped_event_ids"] == [large["event_id"]]
    assert process_pending(e, p, provider, budget_tokens=1000)["status"] == "no_pending"
    assert len(provider.seen) == 1
