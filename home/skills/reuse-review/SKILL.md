---
name: reuse-review
description: Full modular-development procedure behind reusability.md — the pre-edit reuse check and receipt, when to share, extracting the common pipeline, UI variants, and the pre-completion reuse review report. Use before a multi-location change and before reporting completion.
---

# Reuse review — build once, use everywhere

The always-loaded rule `reusability.md` states the must-do lines. This skill is the full
procedure. It applies to UI, backend code, scripts, services, and other development, in
Claude Code and Codex, including when Superpowers executes implementation or review.
Perform both checks without waiting for the user to request a reuse review.

## Before implementation — required reuse check
1. Search existing components, modules, utilities, hooks, configuration and installed
   libraries for the responsibility being changed. Reuse or extend an existing home.
2. Identify the locations needing the same structure or behavior. For substantial
   work, name the shared units and their consumers in the plan; for small edits,
   perform a brief check without adding specification ceremony.
3. Decide what is common and what genuinely varies before writing code. Supply
   differences through data, props, configuration, composition or explicit variants.
4. Before the first implementation edit, record a short reuse map with
   `project-context reuse-preflight` (the native guard supplies current project,
   client and session arguments), and summarize it in the work update or plan:
   common responsibility → authoritative module/component → consumers; list what
   varies. This also applies to small multi-location changes. Do not substitute a
   promise to review later for inspecting the existing implementation.
   The receipt lists responsibilities, shared units, consumers, intended differences
   and inspected source paths. It is valid only for this project/session/turn —
   inside a Claude Code subagent, for that subagent (keep the `agent_id` the hook
   message names); narration alone does not save it. Read-only inspection remains
   available.

## When to share
- With only one demonstrated use, keep the implementation simple and local.
- When a second matching use exists or is part of the agreed task, implement the
  common responsibility once and reuse it in both locations as part of that change.
  Do not wait for a third use or copy an existing implementation.
- Extract the same concept, not merely similar-looking code with different
  responsibilities. Any intentional separate implementation needs a concrete reason
  in the plan or completion report; hypothetical future divergence is not enough.
- This policy replaces the former three-use threshold. Avoid speculative abstractions
  for hypothetical consumers, but do not use that caution to excuse demonstrated duplication.

## Extract the common pipeline, not only a leaf helper
- Compare callers as well as helpers. Sharing a formatter while copying the same
  row definitions, mapping, validation orchestration or markup in each caller is
  incomplete reuse. Move the demonstrated common pipeline into one implementation;
  keep callers responsible for their data and genuinely different presentation.
- For dashboards, inspect headers/navigation, stat-card structure, filter controls
  and event handling separately. Different data, titles, spacing or accent colors
  do not by themselves justify copying their shared structure or behavior.

## UI and location-specific differences
- Reuse shared components for common structure and interaction, including headers,
  filters, stats, tables and dialogs. Shared CSS alone does not satisfy reuse when
  markup or behavior is duplicated.
- Pass labels, values, icons, options and callbacks through the component interface.
- Allow location-specific design through explicit variants, composition or scoped
  classes. Keep overrides isolated; do not copy the component or unintentionally
  change other consumers. Use the project's component library and design tokens.
- Keep page components focused on composition and data. Separate substantial
  sections and business logic into focused modules.

## Non-UI reuse and boundaries
- Keep shared logic, API clients, validation, schemas and configuration in one
  authoritative module and import it wherever the same responsibility is needed.
- Prefer one responsibility, clear interfaces and composition. Do not create a
  giant shared module with unrelated caller-specific branches. Separate genuinely
  different responsibilities while retaining their demonstrated common core.

## Before completion — required reuse check
1. After the last implementation edit, use a read/search/diff tool to inspect the
   actual final shared code AND every affected consumer. A planned review, a test
   run, `git status`, or a recollection of your edits does not satisfy this step.
   Include untracked new files explicitly; an empty git diff cannot review them.
   Inspect the changed code and its consumers for duplicated structure, behavior,
   configuration and styling. Resolve unnecessary duplication introduced or touched
   by the task; do not expand into an unrelated repository-wide refactor.
2. Confirm consumers import the shared implementation and that location-specific
   differences remain isolated. Identify all consumers of changed shared units.
3. Run appropriate checks covering those consumers and supported variants. Report
   any unverified locations honestly; do not label the reuse review passed with
   unresolved duplication or unverified affected behavior.
4. Include a concise **Reuse review** in the completion report: shared responsibility
   and implementation path; all consumer paths; final inspection performed; tests
   and style-variant checks; justified exceptions (or none). Cite real evidence,
   not only "review passed". Do not report completion until steps 1–3 are done.
   If inspection leads to a further code edit, repeat inspection and affected checks.
   For changes with no reusable code affected, say the check is not applicable
   rather than inventing reuse work.

Instruction compliance still requires evidence; this policy is not an automated
guarantee that all duplication will be detected.
