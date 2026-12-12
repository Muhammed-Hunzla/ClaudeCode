# Memory links and a lighter memory step — design

Date: 2026-12-12 · Status: agreed in discussion, awaiting spec review
Branch: `feat/project-context-both-clients` · Amends ADR 0002 (map) within ADR 0003 (active AI)

## 1. Goal

Saved facts in project memory get real links to each other ("this decision depends on that
finding"), made by the AI the user is already working with (Claude in Claude Code, Codex in
Codex) during the memory-saving step it already does every turn. The links:
- let the per-message lookup offer one "related" pointer the keyword search would miss;
- make the Understand Anything memory picture show fact-to-fact connections;
- cost less overall than today, because the repeated format instructions are sent once per
  session instead of every turn.

## 2. Facts measured before design (2026-12-12, ClaudeCode project)

| Measure | Value |
|---|---|
| Saved facts (records) | 567; entities 0; relations 0 |
| Facts sharing a source event with another fact | 396 |
| Memory picture links | 567 catalog→fact, 12 page→topic; **no fact→fact links** |
| Conversation text per memory batch (last 60) | average 5,811 bytes (500 to 16,384), 4.2 chunks |
| Format instructions per batch (`submission_schema`) | about 4 KB as delivered, identical every turn |

The memory saver already accepts `relations` whose ends are existing fact IDs, but the AI is
never told which facts exist, so it always submits none.

### Pilot: how often a worthwhile link exists (2026-12-12)
Read-only, nothing saved. Sample: the 15 newest facts plus 15 random facts from before
2026-12-10. For each, the 6 best keyword matches among earlier current facts were listed (an
approximation of §4.1), and the active AI judged whether any deserved a typed link.

| Sample | At least one worthwhile link | Strong link (resolves, updates, depends on) |
|---|---|---|
| 15 newest | 12 | 9 |
| 15 older, random | 8 | 7 |
| **All 30** | **20 (67%)** | **16 (53%)** |

Typical links: a fix resolving an issue, a task's approval updating its build outcome, a design
depending on a requirement. Typically 1-2 of the 6 candidates were relevant. No link: sibling
"task N passed review" facts, generic verify-pass outcomes, a lone summary record. In 2 facts
the best link was missed by the keyword candidates (the related fact used different words).
Caveats: one judge (the same AI), 30 facts, one project.

## 3. Decisions taken in discussion

| Topic | Decision |
|---|---|
| Where links come from | The active AI, during the existing per-turn memory step (option A). No background AI, no separate provider. |
| Full relink of all facts (`/understand-knowledge`) | Not built; too costly per run. |
| Cost | Pair links with sending the format instructions once per session; measure before and after. |

## 4. Design

### 4.1 Link candidates in each memory batch (`extraction.claim_extraction`)
- After choosing the batch, the engine runs the existing keyword ranking over saved facts
  (`retrieval._memory_list`, the same code the lookup uses) on the batch's text and offers up
  to 6 current (not superseded) facts as `link_candidates: [{id, kind, title}]`, titles cut to
  64 bytes. No candidates → the field is omitted. Cost: about 300-500 bytes per batch.
- The offered IDs are stored with the batch so completion can check them.

### 4.2 Submitting links (`extraction.complete_extraction`)
- A relation joins a fact submitted in this batch to another fact in this batch or to an
  offered candidate. Kinds: `depends_on`, `supports`, `contradicts`, `updates`, `related`.
- At most 6 relations per batch; each still needs a verbatim evidence quote (existing rule).
- An invalid relation (unknown or un-offered end, over the cap, self-link) is dropped and
  listed in the receipt as `skipped_relations`; it never fails the facts in the batch.
- Links are stored as proposed (machine interpretation), like inferred facts.

### 4.3 Format instructions once per session
- `claim_extraction` returns the full `submission_schema` only the first time per client and
  session; later claims return `schema_ref: "extraction-v2 (sent earlier this session)"`.
- "Sent" is tracked with the existing show-once table (`shown_pointers`, locator
  `schema:extraction-v2`), so the existing compaction/clear reset (`reset_shown`, PostCompact)
  resends it after the chat is condensed.
- A `full_schema=true` argument (MCP tool and CLI) resends it on demand; a schema validation
  error returns the compact schema in its message.
- The schema JSON is sent compact (no indentation).

### 4.4 One related pointer in the lookup (`retrieval.pointers`)
- After choosing pointers, if fewer than 5 were chosen and a chosen memory fact has links,
  add at most 1 pointer to a linked fact that is current, not yet shown this session and in
  the same space. Its kind reads `related`. It counts inside the existing 5-pointer, 1,200-byte
  block, so the per-message budget never grows.
- Off switch: `PROJECT_CONTEXT_RELATED=0`.

### 4.5 Links in the memory picture (`routing.py`)
- Each fact page gets a `Related:` line of wikilinks to its linked facts, so Understand
  Anything's existing deterministic parser draws fact-to-fact edges. No AI in the picture step.

### 4.6 Both clients
- Same MCP tools and CLI for Claude Code and Codex; the per-prompt instruction text is unchanged
  apart from naming links as optional.

## 5. Edge cases
- Empty batch or no candidates: behaves exactly as today.
- Candidate superseded between claim and completion: the link is still stored; lookup skips
  superseded facts.
- Forgetting a fact (`project-context forget`) removes its links.
- Old clients that never send relations keep working; schema-once is per session, so a client
  that loses the schema gets it back via `full_schema=true` or the error message.
- Walls: candidates come only from the project's own store; the lookup's space check is reused.

## 6. Acceptance criteria and tests
- Claim offers at most 6 current candidates with 64-byte titles; omits the field when none.
- Relations to offered or same-batch facts are stored; invalid ones are skipped and reported
  without failing the batch; cap enforced.
- Schema is sent on the first claim of a session, not on the second, again after a compact
  reset, and whenever `full_schema=true`.
- Lookup adds at most one `related` pointer, only within the 5-pointer budget, never a shown or
  superseded fact, and none with `PROJECT_CONTEXT_RELATED=0`.
- Fact pages carry `Related:` wikilinks; the rebuilt picture contains fact-to-fact edges.
- **Cost check (go-live gate):** replaying the last 60 real batches, average bytes the AI
  receives per memory step (chunks + schema + candidates) must be lower than today's
  measured baseline. Results are reported with the real numbers.
- Package and installer suites, self-test, lint and types pass.

## 7. Out of scope
- Backfilling links for the existing 567 facts (links accumulate from now on).
- Background or provider-based AI linking; `/understand-knowledge` full relinks.
- Changing the per-prompt hook instruction beyond one short mention of links.
- Commits and pushes: only when the user asks.

Confidence: about 85%. Main assumption: the AI will add useful links when shown a short
candidate list; if it rarely does, the lookup and picture simply behave as today.
