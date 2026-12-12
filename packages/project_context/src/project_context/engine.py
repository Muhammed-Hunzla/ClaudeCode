"""Canonical JSON-compatible facade shared by CLI, MCP and native hooks."""

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import ingest, knowledge, prompts, retrieval, storage
from .identity import Identity

if TYPE_CHECKING:
    from .spaces import Space


class Engine(Identity):
    # Active space (spec §4.6). None = unfiltered: tests, admin commands, and hooks while no
    # walls exist (then every project is personal anyway).
    space: "Space | None" = None

    def projects(self) -> list[dict[str, Any]]:
        """Registered projects, limited to the active space when one is set.

        project_root, connect, bind_session, resolve_project and hook project mentions all
        read this, so a project in another space behaves exactly as an unknown one.
        """
        everything = super().projects()
        if self.space is None:
            return everything
        allowed = retrieval.space_projects(self, self.space, everything)
        return [project for project in everything if project["project_id"] in allowed]

    def admit_root(self, root: Path) -> None:
        # Never enroll (write into) a folder of another space, including the main checkout
        # of a linked worktree that sits in this one.
        if not retrieval.in_space(self.space, root):
            raise ValueError("Project root is outside the active space")

    def register(self, root: Path, name: str | None = None) -> dict[str, Any]:
        result = super().register(root, name)
        self.connect(result["project_id"]).close()
        return result

    def connect(self, project_id: str):
        return storage.connect(self.project_root(project_id))

    def record_session_scope(
        self,
        project_id: str,
        client: str,
        session_id: str,
        branch: str | None = None,
        worktree: str | None = None,
    ) -> dict[str, Any]:
        with self.connect(project_id) as db:
            db.execute(
                "INSERT INTO sessions(client,session_id,project_id,branch,worktree) VALUES(?,?,?,?,?) ON CONFLICT(client,session_id) DO UPDATE SET project_id=excluded.project_id,branch=excluded.branch,worktree=excluded.worktree",
                # Keyed exactly as events store them, so a secret never lands here.
                (
                    ingest.keyed(str(client)),
                    ingest.keyed(str(session_id)),
                    project_id,
                    branch,
                    worktree,
                ),
            )
        return {
            "project_id": project_id,
            "client": client,
            "session_id": session_id,
            "branch": branch,
            "worktree": worktree,
        }

    def session_scope(self, project_id: str, client: str, session_id: str) -> dict[str, Any]:
        with self.connect(project_id) as db:
            row = db.execute(
                "SELECT branch,worktree FROM sessions WHERE client=? AND session_id=?",
                (ingest.keyed(str(client)), ingest.keyed(str(session_id))),
            ).fetchone()
        return dict(row) if row else {"branch": None, "worktree": None}

    def record_event(self, project_id: str, event: dict[str, Any]) -> dict[str, Any]:
        if (
            isinstance(event, dict)
            and "branch" not in event
            and event.get("session_id")
            and event.get("source") in {"codex", "claude-code"}
        ):
            scope = self.session_scope(project_id, event["source"], event["session_id"])
            event = dict(event, branch=scope["branch"])
        return ingest.record_event(self, project_id, event)

    def search_context(
        self,
        project_id: str,
        query: str,
        filters: dict[str, Any] | None = None,
        budget_tokens: int = 2000,
    ) -> dict[str, Any]:
        return retrieval.search_context(self, project_id, query, filters, budget_tokens)

    def fetch_evidence(
        self, project_id: str, event_ids: list[str], budget_tokens: int = 2000
    ) -> dict[str, Any]:
        return retrieval.fetch_evidence(self, project_id, event_ids, budget_tokens)

    def prepare_prompt(
        self,
        project_id: str,
        client: str,
        session_id: str,
        turn_id: str,
        prompt_revision: str,
        prompt: str,
        budget_tokens: int = 2000,
    ) -> dict[str, Any]:
        return prompts.prepare_prompt(
            self, project_id, client, session_id, turn_id, prompt_revision, prompt, budget_tokens
        )

    def record_decision(
        self,
        project_id: str,
        title: str,
        source_event_ids: list[str],
        status: str = "proposed",
        **kwargs: Any,
    ) -> dict[str, Any]:
        return knowledge.record_decision(
            self, project_id, title, source_event_ids, status, **kwargs
        )

    def record_record(
        self,
        project_id: str,
        kind: str,
        title: str,
        source_event_ids: list[str],
        status: str = "proposed",
        **kwargs: Any,
    ) -> dict[str, Any]:
        return knowledge.record_record(
            self, project_id, kind, title, source_event_ids, status, **kwargs
        )

    def record_entity(
        self,
        project_id: str,
        kind: str,
        name: str,
        source: str,
        source_id: str,
        aliases: list[str] | None = None,
    ) -> dict[str, Any]:
        return knowledge.record_entity(self, project_id, kind, name, source, source_id, aliases)

    def get_project_status(self, project_id: str) -> dict[str, Any]:
        with self.connect(project_id) as db:
            return store_status(db, self.project_root(project_id), project_id)

    def claim_extraction(
        self, project_id: str, client: str, session_id: str, full_schema: bool = False
    ) -> dict:
        from .extraction import claim_extraction

        return claim_extraction(self, project_id, client, session_id, full_schema)

    def complete_extraction(
        self,
        project_id: str,
        client: str,
        session_id: str,
        batch_id: str,
        lease_token: str,
        records: list[dict],
        entities: list[dict],
        relations: list[dict],
        reviewed_chunk_ids: list[str],
    ) -> dict:
        from .extraction import complete_extraction

        return complete_extraction(
            self,
            project_id,
            client,
            session_id,
            batch_id,
            lease_token,
            records,
            entities,
            relations,
            reviewed_chunk_ids,
        )

    def extraction_status(self, project_id: str) -> dict:
        from .extraction import extraction_status

        return extraction_status(self, project_id)


def store_status(db: Any, root: Path, project_id: str) -> dict[str, Any]:
    """Counts, revisions and context-map freshness of one store, read through `db`.

    Reads only, so a read-only connection works (health checks use one); the writable
    engine.connect is the caller's choice."""
    result: dict[str, Any] = {
        "project_id": project_id,
        "root": str(root),
        "schema_version": storage.SCHEMA_VERSION,
        "cloud_enabled": False,
    }
    for table in ("events", "records", "jobs", "retrievals"):
        result[table] = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    result.update(projection_state(db))
    policy = db.execute("SELECT value FROM metadata WHERE key='processing_policy'").fetchone()
    result["processing_policy"] = (
        json.loads(policy[0]) if policy else {"enabled": False, "provider": None}
    )
    result["cloud_enabled"] = bool(result["processing_policy"].get("enabled"))
    result["jobs_by_status"] = {
        row[0]: row[1] for row in db.execute("SELECT status,COUNT(*) FROM jobs GROUP BY status")
    }
    result["source_sync"] = [
        dict(row)
        for row in db.execute(
            "SELECT source_id,earliest,latest,last_success,error,status FROM sync_state"
        )
    ]
    result["latest_capture_at"] = db.execute("SELECT MAX(captured_at) FROM events").fetchone()[0]
    result["processing_spent_microunits"] = 0
    result["processing_reserved_microunits"] = 0
    result["processing_runs_by_status"] = {}
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='processing_runs'"
    ).fetchone():
        totals = db.execute(
            "SELECT COALESCE(SUM(cost_microunits),0),COALESCE(SUM(CASE WHEN cost_microunits IS NULL THEN reserved_microunits ELSE 0 END),0) FROM processing_runs"
        ).fetchone()
        result["processing_spent_microunits"] = totals[0]
        result["processing_reserved_microunits"] = totals[1]
        result["processing_runs_by_status"] = {
            row[0]: row[1]
            for row in db.execute("SELECT status,COUNT(*) FROM processing_runs GROUP BY status")
        }
    result.update(context_graph_state(root, result["revision"]))
    return result


CONTEXT_GRAPH = ".project-memory/context/.ua/knowledge-graph.json"
CONTEXT_GRAPH_MAX_BYTES = 10 * 1024 * 1024
# contextProvenance is the graph's last key (context_graph.publish), so its tail holds it.
CONTEXT_GRAPH_TAIL_BYTES = 65536


def projection_state(db: Any) -> dict[str, Any]:
    """The store revision and whether the published context map lags behind it."""
    revision = int(db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0])
    projection = db.execute("SELECT value FROM metadata WHERE key='projection_revision'").fetchone()
    projection_revision = projection[0] if projection else None
    return {
        "revision": revision,
        "projection_revision": projection_revision,
        "projection_stale": projection_revision is None
        or str(projection_revision) != str(revision),
    }


def _graph_revision(graph: Path, bounded: bool) -> Any:
    """contextProvenance.revision; bounded reads only the file's tail when it is large."""
    if bounded and graph.stat().st_size > CONTEXT_GRAPH_TAIL_BYTES:
        with graph.open("rb") as handle:
            handle.seek(-CONTEXT_GRAPH_TAIL_BYTES, 2)
            tail = handle.read().decode("utf-8", "replace")
        start = tail.rfind('"contextProvenance"')
        if start < 0:
            raise ValueError("No context provenance in the graph tail")
        text = "{" + tail[start:]
    else:
        text = graph.read_text()
    return json.loads(text).get("contextProvenance", {}).get("revision")


def context_graph_state(root: Path, revision: int, bounded: bool = False) -> dict[str, Any]:
    """Whether the context-map graph was built from `revision` (graph_stale)."""
    graph = root / CONTEXT_GRAPH
    result: dict[str, Any] = {"graph_path": str(graph), "graph_revision": None, "graph_stale": True}
    if (
        graph.is_file()
        and not graph.is_symlink()
        and graph.stat().st_size <= CONTEXT_GRAPH_MAX_BYTES
    ):
        try:
            graph_revision = _graph_revision(graph, bounded)
            result["graph_revision"] = graph_revision
            result["graph_stale"] = str(graph_revision) != str(revision)
        except (OSError, ValueError, AttributeError):
            result["graph_error"] = "invalid_or_unavailable"
    return result
