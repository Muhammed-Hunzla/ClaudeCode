# <Project Name> — Project Router

Auto-loaded project context. The repo root stays clean: only `README.md` lives
there; everything else is organized under `.claude/`. This file is a thin router —
it points to the docs and pulls the agent guide in.

## Always loaded
@AGENTS.md

## Read on demand — `.claude/`
- `docs/DECISIONS.md`    — why it's built this way (ADRs)
- `docs/ROADMAP.md`      — what's planned / in progress / pending
- `docs/KNOWN_ISSUES.md` — bugs, limitations, tech debt
- `CHANGELOG.md`         — version history

## Project tooling — `.claude/` (present only if the project needs its own)
- `skills/`   — project-specific skills (auto-discovered)
- `agents/`   — project-specific subagents
- `commands/` — project-specific slash commands
- `settings.json` — project hooks & permissions (merges with user-level)

---
_Root has only README.md by design. All config and docs live here in `.claude/`._
