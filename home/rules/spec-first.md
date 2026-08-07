# Spec-first — clarify before building

> This is the **Spec phase** of `workflow.md`. It may be executed directly or by
> Superpowers' brainstorming — either way it must cover the checklist below. Don't
> run it as a *separate* pass on top of a Superpowers brainstorm.

For substantial work, don't jump straight to code from a one-line request. First
**elicit the full requirement, cover the edge cases, write a short spec, get one
quick approval, then execute.** Most bad output comes from an underspecified prompt;
this front-loads the thinking so the work is right the first time.

## When to run this — deliberate, not every prompt
- **Run it for:** features, multi-step or ambiguous tasks, anything integration-heavy
  or where a wrong guess wastes real work.
- **Skip it for:** trivial edits, quick fixes, clear one-liners, and throwaway/
  exploratory work. Don't interrogate the user over a typo fix.

## The flow
1. **Elicit** — ask targeted questions in **one batch** (use `AskUserQuestion`),
   3–6 max. Ask only genuine unknowns — never what the code, context, or docs
   already answer. Cover the checklist below.
2. **Spec** — synthesize a short written spec (goal, requirements, acceptance
   criteria, edge cases, constraints, out-of-scope, approach/plan).
3. **Gate (one approval)** — show the spec. Let the user approve or tweak a line.
   This 5-second check prevents compounding a misread into a lot of wasted work.
4. **Execute** — then implement autonomously against the approved spec.

## Elicitation checklist — cover every aspect
- **Problem/goal** — what are we actually solving? (avoid solving the wrong thing)
- **Requirements** — the concrete functional behavior expected.
- **Success criteria** — what "done and correct" looks like (acceptance criteria).
- **Edge cases & failure modes** — "where does this usually break?" empty/invalid
  input, limits, concurrency, permissions, offline/errors.
- **Constraints** — tech stack, performance, security, timeline, compatibility.
- **Dependencies / integrations** — what it touches or relies on.
- **Scope boundaries** — what is explicitly **out** of scope.
- **Assumptions** — state them and get them confirmed.

## Lean on what's installed
- **Superpowers' `brainstorming` skill** is the elicitation engine — use it for the
  clarify step, and its plan/execute skills for steps 2–4, when the task fits.
  This rule defines **when** to do it and **what to cover**; Superpowers provides the
  **how**. (See `superpowers.md`.)
- **Plan Mode** is a natural vehicle for the spec + approval gate.

## Fit with the rest
- The spec is the **source of truth** for the task; for large work it can seed
  `.claude/docs/DECISIONS.md` (an ADR) or `ROADMAP.md`. (See `documentation.md`.)
- Understand the existing code first (`project-onboarding.md`) before speccing changes.
- Keep questions batched and finite — elicitation should sharpen the work, not stall it.
