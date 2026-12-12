# ADR 0002: One context router and a separate knowledge map

Status: accepted by the user in the project-context implementation plan, 2026-10-28.

The sole saved-context routing entry point is `.project-memory/context/index.md`.
It links to revisioned topic, record and entity catalogs. The local coordinator
reads its revision on every prompt, selects relevant topic evidence and falls back
to project-scoped database search. SQLite remains canonical; navigation pages are
rebuildable projections. Prompt output is bounded independently of archive size.

Understand Anything's tested deterministic knowledge parser and merge scripts
produce `.project-memory/context/.ua/knowledge-graph.json`. This map is independent
of the project's code graph. No AI enrichment or dashboard opening happens as a
side effect. Fingerprints pin the tested upstream scripts. Unsupported upstream
changes leave source evidence searchable and mark map maintenance pending.

Capture is durable before map maintenance. Completed-turn hooks coalesce pending
map work; explicit refresh is also available. Database/projection revisions judge
freshness instead of Git commit hashes. Canonical source IDs distinguish people
with the same display name. Generated map links never establish confirmed facts.
