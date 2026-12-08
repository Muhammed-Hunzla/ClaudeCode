# Active-assistant context extraction

Status: approved by the user on 2026-10-29; implemented; verification evidence is in the task completion report.
Amends the existing system to use the active coding assistant as extractor.

## Selected architecture

Claude Code performs extraction during its own active coding session; Codex does
so during its active session. Both use the same local evidence store, extraction
queue and record-validation interface. No separate API provider or local model is
needed. The assistant's normal session usage includes this work; it is not free
or independent of its context/usage limits.

Direct active-session tool calls are preferred over starting another CLI/model
process: they use the assistant already selected by the user and do not create
recursive agent sessions. The existing optional standalone provider remains off.

## Workflow

1. Capture visible evidence durably as today. Every prompt still performs lookup.
2. Expose a bounded batch of new, unprocessed evidence through shared MCP/CLI tools.
   Include stable event IDs and source revisions. Split long sources into bounded
   chunks so that a small batch is never mistaken for processing an entire archive.
3. Shared instructions and prompt context require the active assistant to extract
   relevant decisions, requirements, tasks, outcomes, entities and relationships
   before ending its turn. Ordinary messages without lasting facts can be marked
   reviewed with no extracted record.
4. The assistant submits structured records with evidence IDs. Local validation
   checks project ownership, allowed record types and provenance. Interpretations
   remain proposed; confirmed records require explicit supporting evidence.
5. Persist an idempotent completion receipt and advance the batch checkpoint only
   after successful validation/storage. Prevent concurrent Claude/Codex sessions
   from processing the same leased batch or duplicating records on retry.
6. Refresh the router/map from canonical records. Preserve pending work on failure
   or interruption. Newly captured final responses are eligible for the next active
   turn; Stop hooks capture data but do not themselves run an AI model.

## Boundaries

Extraction runs while a supported assistant is active, not after all assistants
close. Existing historical backlog is processed in bounded batches over active
turns, with explicit pending/processed/error counts. A hook reminder alone is not
proof of extraction: status reports committed receipts. Exclude hidden reasoning,
retrieval packets and extraction-tool bookkeeping from recursive ingestion.
No changes to project isolation, external-source selection, local retention,
secret filtering or existing API credentials.

## Acceptance

- Both clients can claim and complete batches through the same local interface.
- New decisions/tasks become source-linked records without a separate provider.
- Repeated/concurrent submissions do not duplicate records or consume another
  project's evidence; invalid records do not advance checkpoints.
- Long-source chunking, no-fact batches and interrupted work retain correct coverage.
- Live tests verify actual assistant submissions and persisted receipts for each
  client, rather than merely observing hook output.
