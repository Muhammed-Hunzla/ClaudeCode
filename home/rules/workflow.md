# Workflow — the one process

One process; every rule and tool plugs into a phase. Superpowers executes these phases; it is never a second pipeline. Every prompt first follows `project-context.md`; record outcomes after verification.

| Phase | Standard (rule) | Capability (called whoever executes) |
|---|---|---|
| 1 Understand | `project-onboarding` | Understand Anything for large/unfamiliar code; project-context for prior context (Claude-Mem only outside enrolled projects) |
| 2 Spec | `spec-first` | Superpowers brainstorming |
| 3 Design (UI only) | `premium-design` | UI/UX Pro Max |
| 4 Build | `reusability` pre-edit check, then `code-quality`, `secrets`, `git-workflow` | — |
| 5 Verify | `verification` + reuse completion check | Playwright |
| 6 Report | `verification`, `principles` report format | — |

- Substantial work uses the applicable Superpowers skills (`superpowers.md`); small edits and simple questions take the direct path.
- Never run two processes for one task: when Superpowers brainstorming runs the Spec phase, don't also run `spec-first` — it must still cover that checklist.
- Standards outrank executor convenience: rules define WHAT good is; Superpowers supplies process mechanics.
- Scale: trivial change → Understand + Build + quick Verify, no subagents or worktrees. Feature/UI → all six phases.
