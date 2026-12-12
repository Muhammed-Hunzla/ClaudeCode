# Environment Router

Thin index for user-level Claude Code config. **Do not put rule content here** —
only pointers. Each concern lives in its own file so nothing becomes a monolith.

## Required modular-development checkpoints

@rules/reusability.md

## Always-on rules — `~/.claude/rules/`
Loaded every session, most critical first. One rule per file; how-to detail lives in skills.

- `project-context.md` — EVERY prompt: resolve project, consult main context router, retrieve evidence before repeated questions, capture outcomes
- `workflow.md`          — **the one process (master map)**: phases + which rule/tool owns each; read this first
- `principles.md`        — working habits, context budget, report format (Done / Proof / Not verified / Needs you / Next)
- `reusability.md`       — build once, reuse from the second matching use; required pre-build and completion checks
- `verification.md`      — "done" = verified: verify→fix loop, headless + browser, honest reporting
- `secrets.md`           — creds/keys in gitignored `.env`; env-reference, never paste to chat
- `code-quality.md`      — scope protection, single source of truth + conflict procedure, security baseline
- `git-workflow.md`      — branching, commit format, PR conventions
- `spec-first.md`        — for substantial work: clarify → spec → confidence gate → execute
- `superpowers.md`       — required for substantial work; skip small edits and simple questions
- `documentation.md`     — the six-doc project standard and changelog discipline
- `project-onboarding.md`— bringing a new OR existing project to the doc standard
- `repo-hygiene.md`      — precise generated-state ignores; preserve shared team configuration
- `tooling.md`           — prefer installed skills/plugins/MCPs over hand-rolling
- `understand-anything.md` — build/refresh the codebase knowledge graph
- `claude-mem.md`        — Claude-Mem as a recall aid beside the shared project store
- `premium-design.md`    — default to premium craft on UI; use UI/UX Pro Max; match the project

## Self-routing — no manual index needed
These are auto-discovered by Claude Code from each file's own `description`,
and pulled into context only when relevant:

- **Skills**   — `~/.claude/skills/<name>/SKILL.md`
- **Agents**   — `~/.claude/agents/<name>.md`
- **Commands** — `~/.claude/commands/<name>.md`  (invoke with `/<name>`)

## Machinery — not context
- **Hooks**    — `~/.claude/hooks/*.sh`, wired in `settings.json`
- **MCP**      — `~/.claude/.mcp.json`
- **Plugins**  — managed by the CLI (`claude plugin ...`)

---
_This file and everything it points to is symlinked from the ClaudeCode repo._
_Edit here = edit the repo. Commit to sync across machines._
