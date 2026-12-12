# Superpowers

Superpowers (brainstorm → plan → TDD → subagent implementation → review → finish) is the **required executor for substantial work** in Claude Code and Codex. It runs the `workflow.md` phases; it is not a second process.

- **Use it for** non-trivial or multi-step features, greenfield work worth a plan, anything where TDD, systematic debugging or review adds value, or when asked for a plan or brainstorm: `brainstorming`, `writing-plans`/`executing-plans`, `test-driven-development`, `systematic-debugging`. Scope and risk decide; a complex one-file fix counts.
- **Skip it for** small low-risk edits, typos, simple config tweaks and quick questions — no subagents or worktrees for small changes.
- Say briefly which Superpowers skills apply; its fan-out is expensive, so engage on purpose.
- **Precedence:** Superpowers leads on process; our rules govern standards (`code-quality`, `git-workflow`, `documentation`, security) and win any standards conflict. Any UI it builds consults UI/UX Pro Max; its brainstorm replaces a separate `spec-first` pass.
