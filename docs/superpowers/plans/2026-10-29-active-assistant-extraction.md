# Active Assistant Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. Track steps with checkboxes.

**Goal:** Both active assistants extract source-linked project knowledge automatically and resume unfinished evidence in later sessions.

**Architecture:** A project-local durable queue leases bounded evidence chunks through shared MCP/CLI. Atomic validated submission creates records and receipts. Prompt hooks require a bounded pass; Stop verifies completion without spawning AI.

**Tech Stack:** Python 3.11+, SQLite, FastMCP, pytest, native Claude Code/Codex hooks.

## Global Constraints

- Existing project; user approved `docs/superpowers/specs/2026-10-29-active-assistant-extraction-design.md`.
- Same active assistant performs extraction; no separate API provider/local model or recursively spawned AI.
- No commits, push, merge or unrelated configuration changes. Preserve dirty work.
- Feature branch/stable checkout retained because live client symlinks target it.
- Exclude hidden reasoning, retrieval packets and extraction-tool bookkeeping from recursive ingestion.
- Unfinished batches remain pending across sessions; no-fact review is valid; failure is not completion.

### Task 1: Durable extraction engine and tools

**Files:** Create `packages/project_context/src/project_context/extraction.py` and `packages/project_context/tests/test_extraction.py`; modify `knowledge.py`, `engine.py`, `mcp_server.py`, `cli.py`, `storage.py` where needed.

**Interfaces:** `claim_extraction(engine, project_id, client, session_id)` returns batch_id, lease_token, chunks (chunk_id,event_id,revision,body,source,role), submission schema and counts. `complete_extraction(engine, project_id, client, session_id, batch_id, lease_token, records, entities, relations, reviewed_chunk_ids)` requires exact chunk coverage. `extraction_status(engine, project_id)` reports pending/leased/completed/errors. Expose same through CLI/MCP.

- [x] Write tests first for chunking, restart persistence, no-fact completion, concurrent leases, expiry/reclaim, identical retry, invalid ownership, rollback, provenance/status, redaction and status.

```python
def test_interrupted_batch_resumes(engine, project):
    from project_context.extraction import claim_extraction, extraction_status
    engine.record_event(project, {'source': 'codex', 'source_id': 'one', 'session_id': 's', 'role': 'user', 'body': 'Use SQLite for project memory.'})
    assert claim_extraction(engine, project, 'codex', 's')['chunks']
    assert extraction_status(engine, project)['pending_chunks'] > 0
```

- [x] Run `uv run --extra mcp --project packages/project_context pytest packages/project_context/tests/test_extraction.py -q`; record expected missing-module failure.
- [x] Implement transactional leases and bounded UTF-8 chunks/stable identities. Reuse shared transactional knowledge validation. Failed submission rolls back all records/checkpoints. Check lease token, project/session/client and expiry. Idempotent receipts reject changed payload retries. Preserve source revisions. Provide strict JSON schema. Entity/relationship evidence must be in leased chunks; endpoints must belong to project or submitted batch. Confirmed records require explicit verbatim authoritative/user support; inferred records proposed. Secret redaction retained.
- [x] Run focused and existing knowledge tests, Ruff/mypy. Report exact outcomes.

### Task 2: Automatic lifecycle and shared instructions

**Files:** `hooks.py`, `imports.py` if needed, `routing.py`, `home/rules/project-context.md`, `home/skills/project-context/SKILL.md`, new `tests/test_extraction_hooks.py` in package.

**Interfaces:** Task 1 APIs. Prompt advertises exact project/client/session and tool/CLI commands. Per-turn durable receipt baseline permits one Stop continuation if a pass is missing; a repeated failure degrades visibly without looping. One bounded pass per turn, final response eligible next turn.

- [x] Add failing tests for both client instructions, completed receipt Stop, missing receipt continuation, repeated Stop loop prevention, fallback/errors and recursive ingestion exclusion.

```python
for client in ('codex', 'claude-code'):
    output = handle_hook(engine, client, {'hook_event_name': 'UserPromptSubmit', 'session_id': client, 'project_ref': project, 'prompt': 'Continue'})
    assert 'claim_extraction' in output['hookSpecificOutput']['additionalContext']
```

- [x] Run tests red, then implement the lifecycle using verified native hook continuation schema. Preserve lookup byte budget and degraded fallback. Neither Stop nor any hook runs AI. Shared instructions teach bounded review, no-fact submissions, provenance and resumability.
- [x] Project extracted relations as bounded wiki links between canonical entity/record pages so the existing Understand Anything parser maps the new relationships. Include a regression verifying distinct endpoints and provenance without expanding the main router unboundedly.
- [x] Run hook/import/routing regressions and lint/type checks. Report outcomes.

### Task 3: Acceptance and review

**Files:** `docs/PROJECT_CONTEXT.md`, spec status, `docs/decisions/0003-active-assistant-extraction.md`; synthetic harness/report in current task work folder outside Git.

- [x] Run real Claude Code and Codex with synthetic decisions and local tools enabled. Assert actual model submissions, persisted records and receipts. Leave a batch pending and verify a later session resumes after lease expiry. Do not equate reminders with completion.
- [x] Document active-session usage, bounded backlog, counts, final-response eligibility and failures. No processing while all assistants closed.
- [x] Run package/installer tests, Ruff, mypy, build, shell checks, diff check; independent review and regressions for findings.
- [x] Report native MCP reload/restart needs truthfully without production trust bypass; no commits.
