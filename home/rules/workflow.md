# Workflow — the one process

One process; every rule and tool plugs into a phase. Every prompt first follows `project-context.md`; record outcomes after verification.

| Phase | Standard | Capability (whoever executes) |
|---|---|---|
| 1 Understand | read before changing; new/undocumented project: `/bootstrap` | code map; project-context |
| 2 Spec | `spec-first.md` | Superpowers brainstorming |
| 3 Design (UI only) | `premium-design.md` (design receipt, visual proof) | UI/UX Pro Max |
| 4 Build | `reusability` pre-edit check, then `code-quality`, `secrets`, `git-workflow` | — |
| 5 Verify | `verification` + reuse completion check | Playwright |
| 6 Report | `verification` report format; docs below | — |

- **Superpowers** (brainstorm → plan → TDD → subagents → review → finish) is the required executor for substantial work in both clients: non-trivial or multi-step features, greenfield work worth a plan, work where TDD, systematic debugging or review adds value, or when asked for a plan or brainstorm. Scope and risk decide; a complex one-file fix counts. Say briefly which of its skills apply; its fan-out is expensive.
- **Scale:** small low-risk edits, typos, simple config and quick questions take the direct path (Understand + Build + quick Verify) — no subagents or worktrees. Feature/UI → all six phases.
- **Never run two processes for one task:** when Superpowers brainstorming runs the Spec phase, don't also run `spec-first` — it must still cover that checklist. Superpowers leads on process; these rules govern standards and win any conflict.
- **Docs:** every project keeps six living docs (README, AGENTS.md, CHANGELOG, docs/DECISIONS, docs/ROADMAP, docs/KNOWN_ISSUES); update them while finishing; status only in ROADMAP, decisions only in DECISIONS; add a `- [Area] summary` CHANGELOG line only after the verify gate passes. Standard: the `project-docs` skill.
