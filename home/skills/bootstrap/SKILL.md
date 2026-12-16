---
name: bootstrap
description: Bring a new or existing project to the six-doc standard (README, AGENTS.md, CHANGELOG, DECISIONS, ROADMAP, KNOWN_ISSUES) — classify new vs existing, scaffold only missing docs from templates, reconstruct them from code and git history, then audit. Use when onboarding a project, when its governance docs are missing, or when asked to bootstrap.
---

Read and follow the canonical workflow at `../../commands/bootstrap.md` relative to this skill directory, and the doc standard in `../project-docs/SKILL.md`. Adapt invocation syntax to the active client. Templates live at the repository's `templates/` directory (three parents above this skill); `~/.claude/templates` is a Claude installation link. The doc-keeper audit is `../../agents/doc-keeper.md`: in a client without agents, perform it read-only yourself and report stale or missing docs precisely. Preserve existing authoritative documentation and never overwrite it.
