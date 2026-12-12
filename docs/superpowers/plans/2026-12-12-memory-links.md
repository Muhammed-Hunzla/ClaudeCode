# Memory links Implementation Plan

> For agentic workers: executed inline with superpowers:test-driven-development in the build copy
> `.superpowers/sdd/2026-12-12-memory-links/work`, then copied into the live repo.

**Goal:** per-turn fact-to-fact links made by the active AI, one "related" lookup pointer, and the
extraction schema sent once per session. Spec: `docs/superpowers/specs/2026-12-12-memory-links-design.md`.

**Architecture:** extend `extraction.py` (claim offers candidates, complete validates links) and
`retrieval.py` (shared ranked-records query, related pointer). Reuse the `relations` table, the
`shown_pointers` show-once table and the existing `## Relationships` wiki section.

## Global constraints
- Candidates: at most 6, current facts only, titles cut to 64 bytes; omitted when none.
- Link kinds: `depends_on`, `supports`, `contradicts`, `updates`, `related`; at most 6 per batch.
- Invalid links are skipped and reported (`skipped_relations`); facts always save.
- Schema locator `schema:extraction-v2`; reset with startup/clear/compact; `full_schema=true` resends.
- Related pointer: at most 1, inside the 5-pointer block; off with `PROJECT_CONTEXT_RELATED=0`.
- No schema version bump: one new derived table `batch_link_candidates` (IF NOT EXISTS).

## Task 1: shared ranked-records query and link candidates
- `retrieval.ranked_records(db, terms, limit)` extracted from `_memory_list`; `_memory_list` uses it.
- `extraction.batch_terms(texts)`: top 40 terms by frequency (ties by first occurrence).
- `claim_extraction` stores and returns `link_candidates`.
- Tests: candidates offered and stored; none → field absent; superseded excluded; cap 6; title cut.

## Task 2: link validation on completion
- Record-to-record links: kind in the five kinds; ends are same-batch facts or offered candidates;
  self-links, unknown ends and links past 6 are skipped into `skipped_relations`.
- Entity links keep today's rules, but an invalid end is skipped, not an error.
- Tests: stored link; each skip reason; facts saved when all links are invalid.

## Task 3: schema once per session
- `claim_extraction(..., full_schema=False)`; first claim per client+session (or after reset, or
  `full_schema`) returns `submission_schema`, otherwise `schema_ref`. Compact JSON output.
- MCP tool and CLI accept `full_schema`; validation errors carry the compact schema.
- Instruction text names the schema-once behaviour and optional links.
- Tests: first/second claim, compact reset, full_schema, error message.

## Task 4: related pointer
- After choosing pointers (< 5), add one linked current fact not shown, kind `related`.
- Tests: added when linked; never a shown/superseded fact; not when 5 chosen; env switch off.

## Task 5: picture, docs, cost check, verify
- Test: a stored link appears under `## Relationships` and the context graph has a fact-to-fact edge.
- Docs: PROJECT_CONTEXT.md, ADR 0011, CHANGELOG, project-context skill.
- Cost check: replay the last 60 live batches on a copy of the store; report bytes before/after.
- Full package and installer suites, self-test, lint, types; then copy into live and re-verify.
