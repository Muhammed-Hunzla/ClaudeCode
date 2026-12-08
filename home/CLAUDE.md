# Environment Router

Thin index for user-level Claude Code config. **Do not put rule content here** —
only pointers. Each concern lives in its own file so nothing becomes a monolith.

## Required modular-development checkpoints

@rules/reusability.md

## Always-on rules — `~/.claude/rules/`
Loaded every session. One rule per file.

- `project-context.md` — EVERY prompt: resolve project, consult main context router, retrieve evidence before repeated questions, capture outcomes
- `workflow.md`          — **the one process (master map)**: phases + which rule/tool owns each; read this first
- `code-quality.md`      — single source of truth, DRY, naming, security baseline
- `reusability.md`       — build once, reuse from the second matching use; required pre-build and completion checks
- `git-workflow.md`      — branching, commit format, PR conventions
- `documentation.md`     — the six-doc project standard (README, AGENTS.md, ADRs, ROADMAP, KNOWN_ISSUES)
- `project-onboarding.md`— bringing a new OR existing project to the doc standard
- `tooling.md`           — prefer installed skills/plugins/MCPs over hand-rolling
- `spec-first.md`        — for substantial work: clarify → spec → confidence gate → execute
- `verification.md`      — "done" = verified: verify→fix loop, headless + browser, honest reporting
- `repo-hygiene.md`      — precise generated-state ignores; preserve shared team configuration
- `secrets.md`           — creds/keys in gitignored `.env`; env-reference, never paste to chat
- `superpowers.md`       — required for substantial work; skip small edits and simple questions
- `claude-mem.md`        — persistent memory as a recall aid; the memory hierarchy
- `understand-anything.md` — build/refresh the codebase knowledge graph (aggressive)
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
