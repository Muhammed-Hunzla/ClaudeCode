---
name: spec-first
description: Full spec-first procedure — batched clarifying questions, the elicitation checklist, a short written spec with acceptance criteria and edge cases, and the 80% confidence gate before building. Use for features, multi-step, ambiguous or integration-heavy work.
---

# Spec-first — clarify before building

This is the Spec phase of `workflow.md`. It may be executed directly or by
Superpowers' brainstorming — either way it must cover the checklist below. Don't run
it as a separate pass on top of a Superpowers brainstorm.

For substantial work, don't jump straight to code from a one-line request. First
elicit the full requirement, cover the edge cases, write a short spec, apply the
confidence-based approval rule below, then execute. Most bad output comes from an
underspecified prompt; this front-loads the thinking.

## When to run this — deliberate, not every prompt
- Run it for: features, multi-step or ambiguous tasks, anything integration-heavy or
  where a wrong guess wastes real work.
- Skip it for: trivial edits, quick fixes, clear one-liners, and throwaway/
  exploratory work. Don't interrogate the user over a typo fix.

## The flow
1. **Elicit** — ask targeted questions in one batch (use `AskUserQuestion`), 3–6 max.
   Ask only genuine unknowns — never what the code, context, or docs already answer.
   Cover the checklist below.
2. **Spec** — synthesize a short written spec (goal, requirements, acceptance
   criteria, edge cases, constraints, out-of-scope, approach/plan).
3. **Confidence gate** — show the spec and estimate confidence in understanding the
   requirements and choosing a suitable approach. At 80% or higher, proceed without
   requesting plan approval. Below 80%, explain the uncertainty and ask for
   clarification or approval before implementation. Reuse approval already given.
4. **Execute** — implement against the spec once this gate is satisfied.

Confidence is a practical estimate, not a measured probability of success. Base it on
available project evidence, requirement clarity, dependencies, edge cases and
verification options. State the estimate and important assumptions in the spec;
material unresolved requirements prevent an 80% assessment. Do not inflate a score to
avoid asking. A request to plan only or wait for review always takes precedence. This
user-selected policy also governs Superpowers skill approval steps. It does not
authorize commits, pushes, publishing, destructive actions, or missing access; those
keep their separate authorization rules.

## Elicitation checklist — cover every aspect
- **Problem/goal** — what are we actually solving? (avoid solving the wrong thing)
- **Requirements** — the concrete functional behavior expected.
- **Success criteria** — what "done and correct" looks like (acceptance criteria).
- **Edge cases & failure modes** — "where does this usually break?" empty/invalid
  input, limits, concurrency, permissions, offline/errors.
- **Constraints** — tech stack, performance, security, timeline, compatibility.
- **Dependencies / integrations** — what it touches or relies on.
- **Scope boundaries** — what is explicitly out of scope.
- **Assumptions** — state them and get them confirmed.

## Lean on what's installed
- Superpowers' `brainstorming` skill is the elicitation engine — use it for the
  clarify step, and its plan/execute skills for steps 2–4, when the task fits. This
  procedure defines when to do it and what to cover; Superpowers provides the how.
- Plan Mode is a natural vehicle for the spec and approval gate.

## Fit with the rest
- The spec is the source of truth for the task; for large work it can seed
  `docs/DECISIONS.md` (an ADR) or `ROADMAP.md` (see `documentation.md`).
- Understand the existing code first (`project-onboarding.md`) before speccing changes.
- Keep questions batched and finite — elicitation should sharpen the work, not stall it.
