"""Official MCP SDK adapter; all business behavior stays in Engine."""

from typing import Any


def serve(engine: Any) -> None:
    from mcp.server.fastmcp import FastMCP

    from .retrieval import current_space

    if engine.space is None:
        # Memory isolation (spec §4.6): tools see only projects in the launching space. The
        # server has no session of its own, so CLAUDE_PROJECT_DIR or the cwd decides.
        engine.space = current_space()
    server = FastMCP("project-context")

    @server.tool()
    def register_project(root: str, name: str | None = None) -> dict:
        """Enroll an explicitly established project and initialize its local context router."""
        from pathlib import Path

        from .routing import publish_context as publish
        from .spaces import with_wall_refresh

        result = engine.register(Path(root), name)
        publish(engine, result["project_id"])
        return with_wall_refresh(result, Path(result["root"]))

    @server.tool()
    def bind_session(client: str, session_id: str, project_id: str) -> dict:
        """Remember an explicit chat-to-project association."""
        return engine.bind_session(client, session_id, project_id)

    @server.tool()
    def record_entity(
        project_id: str,
        kind: str,
        name: str,
        source: str,
        source_id: str,
        aliases: list[str] | None = None,
    ) -> dict:
        """Record source-scoped people or entities; never merge solely by display name."""
        return engine.record_entity(project_id, kind, name, source, source_id, aliases)

    @server.tool()
    def resolve_project(
        client: str,
        session_id: str,
        explicit_ref: str | None = None,
        workspace_roots: list[str] | None = None,
    ) -> dict:
        """Resolve explicit project or established session/workspace without guessing."""
        return engine.caller_resolve(client, session_id, explicit_ref, workspace_roots)

    @server.tool()
    def search_context(
        project_id: str, query: str, filters: dict | None = None, budget_tokens: int = 2000
    ) -> dict:
        """Search bounded project-owned evidence before asking the user for missing context."""
        return engine.search_context(project_id, query, filters, budget_tokens=budget_tokens)

    @server.tool()
    def fetch_evidence(project_id: str, event_ids: list[str], budget_tokens: int = 2000) -> dict:
        """Fetch source evidence for specific IDs within this project only."""
        return engine.fetch_evidence(project_id, event_ids, budget_tokens)

    @server.tool()
    def record_event(project_id: str, event: dict) -> dict:
        """Capture visible work evidence; never submit secrets or hidden reasoning."""
        return engine.record_event(project_id, event)

    @server.tool()
    def record_decision(
        project_id: str, title: str, source_event_ids: list[str], status: str = "proposed"
    ) -> dict:
        """Store an evidence-backed decision. Inference remains proposed."""
        return engine.record_decision(project_id, title, source_event_ids, status)

    @server.tool()
    def prepare_prompt(
        project_id: str,
        client: str,
        session_id: str,
        turn_id: str,
        prompt_revision: str,
        prompt: str,
        budget_tokens: int = 2000,
    ) -> dict:
        """Perform a fresh routed lookup and emit a durable retrieval receipt."""
        return engine.prepare_prompt(
            project_id, client, session_id, turn_id, prompt_revision, prompt, budget_tokens
        )

    @server.tool()
    def record_knowledge(
        project_id: str,
        kind: str,
        title: str,
        source_event_ids: list[str],
        status: str = "proposed",
        body: str | None = None,
        subject_key: str | None = None,
        valid_from: str | None = None,
    ) -> dict:
        """Record source-backed requirements, tasks, findings and outcomes.

        status is proposed or confirmed (confirmed needs user or authoritative-document
        evidence); observed is hook-only and rejected. Use proposed or confirmed; the other
        lifecycle statuses are managed by the store. subject_key such as
        status:<thing> or owner:<thing> makes the newest fact win; valid_from is ISO-8601.
        """
        return engine.record_record(
            project_id,
            kind,
            title,
            source_event_ids,
            status,
            body=body or title,
            subject_key=subject_key,
            valid_from=valid_from,
        )

    @server.tool()
    def condense_memory(project_id: str, topic: str | None = None) -> dict:
        """Summarise topics whose current records exceed ~200 lines; summaries cite members."""
        from .knowledge import condense

        return condense(engine, project_id, topic)

    @server.tool()
    def get_project_status(project_id: str) -> dict:
        """Report capture, retrieval and projection state."""
        return engine.get_project_status(project_id)

    @server.tool()
    def publish_context(project_id: str) -> dict:
        """Refresh the one main router and its linked knowledge pages."""
        from .routing import publish_context as publish

        return publish(engine, project_id)

    @server.tool()
    def select_routes(project_id: str, prompt: str) -> dict:
        """Read the project's current router and select topic/evidence directions."""
        from .routing import select_routes as select

        return select(engine, project_id, prompt)

    @server.tool()
    def refresh_context_graph(project_id: str) -> dict:
        """Build a separate deterministic Understand Anything context map; no AI calls."""
        from .context_graph import refresh_context_graph as refresh

        return refresh(engine, project_id)

    @server.tool()
    def claim_extraction(
        project_id: str, client: str, session_id: str, full_schema: bool = False
    ) -> dict:
        """Lease bounded visible evidence for active-assistant review; no model is spawned.

        The submission schema comes once per session (then `schema_ref`); pass
        full_schema=true to get it again. `link_candidates` are earlier facts a new fact may link to.
        """
        return engine.claim_extraction(project_id, client, session_id, full_schema)

    @server.tool()
    def complete_extraction(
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
        """Atomically submit quoted knowledge and exact reviewed chunk coverage."""
        return engine.complete_extraction(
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

    @server.tool()
    def extraction_status(project_id: str) -> dict:
        """Report committed review receipts, pending chunks and expired leases."""
        return engine.extraction_status(project_id)

    server.run(transport="stdio")
