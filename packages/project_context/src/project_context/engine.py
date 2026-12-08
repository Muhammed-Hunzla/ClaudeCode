"""Canonical JSON-compatible facade shared by CLI, MCP and native hooks."""

import json
from pathlib import Path
from typing import Any

from . import ingest, knowledge, prompts, retrieval, storage
from .identity import Identity


class Engine(Identity):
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
                (client, session_id, project_id, branch, worktree),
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
                (client, session_id),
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
            result: dict[str, Any] = {
                "project_id": project_id,
                "root": str(self.project_root(project_id)),
                "schema_version": storage.SCHEMA_VERSION,
                "cloud_enabled": False,
            }
            for table in ("events", "records", "jobs", "retrievals"):
                result[table] = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            result["revision"] = int(
                db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0]
            )
            projection = db.execute(
                "SELECT value FROM metadata WHERE key='projection_revision'"
            ).fetchone()
            result["projection_revision"] = projection[0] if projection else None
            result["projection_stale"] = result["projection_revision"] is None or str(
                result["projection_revision"]
            ) != str(result["revision"])
            policy = db.execute(
                "SELECT value FROM metadata WHERE key='processing_policy'"
            ).fetchone()
            result["processing_policy"] = (
                json.loads(policy[0]) if policy else {"enabled": False, "provider": None}
            )
            result["cloud_enabled"] = bool(result["processing_policy"].get("enabled"))
            result["jobs_by_status"] = {
                row[0]: row[1]
                for row in db.execute("SELECT status,COUNT(*) FROM jobs GROUP BY status")
            }
            result["source_sync"] = [
                dict(row)
                for row in db.execute(
                    "SELECT source_id,earliest,latest,last_success,error,status FROM sync_state"
                )
            ]
            result["latest_capture_at"] = db.execute(
                "SELECT MAX(captured_at) FROM events"
            ).fetchone()[0]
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
                    for row in db.execute(
                        "SELECT status,COUNT(*) FROM processing_runs GROUP BY status"
                    )
                }
        graph = self.project_root(project_id) / ".project-memory/context/.ua/knowledge-graph.json"
        result["graph_path"] = str(graph)
        result["graph_revision"] = None
        result["graph_stale"] = True
        if graph.is_file() and not graph.is_symlink() and graph.stat().st_size <= 10 * 1024 * 1024:
            try:
                revision = (
                    json.loads(graph.read_text()).get("contextProvenance", {}).get("revision")
                )
                result["graph_revision"] = revision
                result["graph_stale"] = str(revision) != str(result["revision"])
            except (OSError, ValueError, AttributeError):
                result["graph_error"] = "invalid_or_unavailable"

        return result

    def claim_extraction(self, project_id: str, client: str, session_id: str) -> dict:
        from .extraction import claim_extraction

        return claim_extraction(self, project_id, client, session_id)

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
