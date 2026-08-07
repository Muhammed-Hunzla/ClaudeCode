# Workflow — the one process (master map)

There is **one process**, and every other rule and tool plugs into a **phase** of it.
There is *not* a second, competing pipeline: Superpowers is an **executor** you delegate
a phase to — not a parallel process. This rule is the map that resolves all overlap.

## The phases (the spine)
Scale depth to the task (trivial edits skip most of this — see each phase's rule).

1. **Understand** — `project-onboarding`. Large/unfamiliar code → **Graphify**; prior
   context → **claude-mem**.
2. **Spec** — `spec-first`: clarify (batched questions) → short written spec with
   acceptance criteria + edge cases → one approval.
3. **Design** *(UI work only)* — `premium-design`: consult **UI/UX Pro Max**; craft
   principles; match the project's aesthetic.
4. **Build** — `code-quality` · `reusability` · `secrets` · `git-workflow`.
5. **Verify** — `verification`: verify→fix loop, headless tests + **visible browser**
   (Playwright), checked against the acceptance criteria.
6. **Report** — honest "done" with evidence (`verification`).

## Three roles — standard vs executor vs capability
- **Standard (WHAT):** the rules define each phase and what "good" means. Non-negotiable.
- **Executor (HOW):** by default **I execute the phases directly.** For non-trivial work
  I hand a phase to **Superpowers** *on purpose* when its rigor earns the cost
  (deliberate — see `superpowers.md`). Superpowers is one executor, never a separate process.
- **Capability (WITH):** tools are consulted at their phase **regardless of executor**:
  Understand → Graphify / claude-mem · Design → UI/UX Pro Max · Verify → Playwright.

## Precedence — how overlaps resolve
- **Never run two processes for one task.** If Superpowers executes the Spec phase
  (its brainstorming), that *is* the spec step — do **not** also run `spec-first`
  separately; its brainstorm must simply cover the `spec-first` checklist.
- **A phase's capability is called whoever executes.** Building a UI **always** consults
  **UI/UX Pro Max** at the Design phase — whether I build it or Superpowers does.
- **Standards outrank executor convenience.** Superpowers provides *process mechanics*;
  code quality, security, and honest reporting (the rules) always win on the *WHAT*.

## Scale it
- Trivial change → Understand + Build + a quick Verify. No subagents/worktrees.
- Feature / UI → all six phases, design phase included.
