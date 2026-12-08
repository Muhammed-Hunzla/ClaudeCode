# Superpowers

[Superpowers](https://github.com/obra/superpowers) is an installed skills framework
that enforces a disciplined engineering pipeline:
`brainstorm → plan → TDD → subagent implementation → code review → finish`, often
using ephemeral subagents and git worktrees. Its skills auto-trigger by context.

**Policy: required for all substantial work.** Claude Code and Codex must use the applicable Superpowers skills. Skip the full pipeline for small edits and simple questions.

**Superpowers is an executor, not a process.** It runs the phases defined in
`workflow.md` (the one process) — it is *not* a second pipeline. When you engage it,
it must satisfy each phase's standard (the rules) and call each phase's capability —
in particular, **any UI it builds must consult UI/UX Pro Max at the Design phase**
(see `premium-design.md`). Don't also run `spec-first` separately when Superpowers'
brainstorming is executing the Spec phase — its brainstorm covers that checklist.

## Use Superpowers for
- Non-trivial or multi-step features, and greenfield work worth a written plan.
- Anything where TDD, systematic debugging, or a review pass genuinely adds value.
- When the user asks for a plan, brainstorm, or rigorous implementation.

Lean into its skills here: `brainstorming` before design, `writing-plans` /
`executing-plans`, `test-driven-development`, `systematic-debugging`.

## Skip Superpowers for
- Small, low-risk edits, typos, simple configuration tweaks, and quick questions.
- Scope and risk determine whether work is substantial; a complex one-file fix still requires Superpowers.
- Do **not** spin up subagents or git worktrees for small changes — it wastes
  tokens and time. Just make the change.

## Precedence — how it composes with our rules
- **Process** (how work flows): Superpowers leads when engaged — its TDD/debugging/
  plan skills define the steps.
- **Standards** (what "good" means): our rules still govern — `code-quality.md`
  (single source of truth, security), `git-workflow.md` (branch/commit/PR format),
  `documentation.md` (keep the six docs living). Superpowers does not override these.
- If the two ever conflict on a standard, our rules win; on process, Superpowers wins.

## Cost awareness
The subagent fan-out is powerful but expensive. Engage it on purpose, not reflexively.
State briefly which Superpowers skills apply. Skip them only for small edits and simple questions.
