# Reusability — build once, use everywhere

Canonical modular-development policy for Claude Code and Codex (UI, backend, scripts, services), also under Superpowers. Do both checks unasked. Full procedure: the `reuse-review` skill.

## Before the first edit (receipt enforced by hook)
1. Search existing components, modules, utilities, hooks, config and installed libraries for the responsibility; reuse or extend its existing home.
2. Find every location needing the same structure or behavior; decide what is common and what varies (differences via data, props, config, composition or explicit variants).
3. Record the map with `project-context reuse-preflight` (responsibility → authoritative unit → consumers; differences; inspected paths) and summarize it in the plan or update — small multi-location edits too. Narration or a promise to review later saves nothing. In a subagent keep the `agent_id` the hook message names.

## When to share
- One demonstrated use: keep it local. A second matching use (existing or in this task): implement once and reuse in both now — don't wait for a third or copy.
- Extract the same concept, not look-alike code. Share the common pipeline (mapping, validation, row definitions, markup, events), not only a leaf helper; callers keep their data and real differences.
- UI: shared components for headers, filters, stats, tables, dialogs (shared CSS alone is not reuse); location-specific design via variants, composition or scoped classes with the project's components and tokens.
- Non-UI: one authoritative module per responsibility; no giant modules with caller-specific branches; no speculative abstractions. A separate implementation needs a concrete stated reason.

## Before completion
1. After the last edit, read the final shared code AND every affected consumer, untracked files included (tests, `git status` or memory don't count). Resolve duplication the task introduced or touched; no unrelated refactors.
2. Confirm consumers import the shared unit and differences stay isolated; run checks over all consumers and variants; report unverified locations honestly.
3. Report a **Reuse review**: shared unit and path, consumer paths, inspection done, tests/variant checks, justified exceptions (or none) — or "not applicable". Repeat after any further edit.
