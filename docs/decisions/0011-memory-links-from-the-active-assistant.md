# 0011: Memory links from the active assistant

Status: Accepted, 2026-12-12. Amends ADR 0002 (the map) within ADR 0003 (the active assistant).

Saved facts had no links to each other: the memory picture (ADR 0002) linked only its catalog
to each fact, and the extraction schema's `relations` were always empty because the assistant
never knew which earlier facts existed. A read-only pilot on 30 real facts found a worthwhile
link for 20 (16 strong). The memory step also resent about 4 KB of identical schema every turn.

Decision, at the user's choice ("per-turn links plus sending the repeated instructions once per
session"):

- **Link candidates.** Each memory batch offers up to 6 current facts found by the same keyword
  ranking the lookup uses (`retrieval.ranked_records`, on the batch's most frequent words).
- **Links by the active assistant.** Claude or Codex may link a new fact to a batch fact or an
  offered candidate with one of `depends_on`, `supports`, `contradicts`, `updates`, `related`
  (at most 6 per batch, each with a verbatim quote). Invalid fact links are skipped and reported
  in the receipt; they never cost the facts. Links stay machine interpretations.
- **Schema once per session.** The schema is tracked in the show-once table and resent after
  startup, clear or compaction, on `full_schema=true`, and in any schema error.
- **One related pointer.** When fewer than 5 pointers qualify, the lookup may add one linked,
  current, unseen fact as `related`, inside the existing 5-line budget
  (`PROJECT_CONTEXT_RELATED=0` turns it off).

Consequences. The map's `## Relationships` sections now carry real fact-to-fact links, so the
Understand Anything picture shows them; the map is still not an authority. Link suggestions are
keyword-based, so a related fact worded differently can be missed. No background or provider AI
is used: links exist only where an active session made them, and older facts gain links only as
new facts link to them. Entity relationships keep their original contract.
