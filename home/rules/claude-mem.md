# Claude-mem

[claude-mem](https://github.com/thedotmack/claude-mem) is an installed persistent-
memory plugin. It automatically captures session activity, compresses it with AI
into a local SQLite + vector store, and re-injects relevant context at SessionStart.
It runs a local worker service and captures everything locally.

**Role: recall aid — NOT the source of truth.**

## The memory hierarchy (keep each in its lane)
1. **Local project docs** — `.claude/docs/{DECISIONS,ROADMAP,KNOWN_ISSUES}.md`,
   `.claude/CHANGELOG.md` (gitignored, local — see `repo-hygiene.md`), plus the
   shared `README.md`. The authoritative, deliberate project record. **Source of
   truth for the project.**
2. **Curated file-memory** — `~/.claude/.../memory/`. Durable personal facts and
   preferences that don't belong in a repo. Authoritative for the user.
3. **claude-mem** — automatic recall of *what happened* across past sessions.
   A convenience layer that saves re-explaining context.

## Rules
- **Write authoritative things down.** Decisions that must persist go into an ADR
  (`DECISIONS.md`) or a curated memory — not left to live only in claude-mem's DB.
  claude-mem is recall, not record.
- **Trust, but verify.** claude-mem injects a compressed summary of prior work; if
  it conflicts with the local project docs or the actual code, the docs and code win.
- **Don't duplicate effort.** If claude-mem already surfaced relevant prior context,
  don't re-derive it — but still confirm it against current reality before acting.
- **It complements, never replaces, the doc discipline** in `documentation.md`.

## Operational notes
- Its 5 lifecycle hooks coexist with our 2 governance hooks (hook arrays are additive).
- Background service + local capture were accepted deliberately; nothing leaves the
  machine (stored in `~/.claude-mem`). Compression uses the agent-sdk (minor token cost).
- **Worker must be running** to capture: `npx claude-mem start` (UI at
  http://127.0.0.1:37701). Memory injection begins on the *second* session in a
  project. Fresh installs handle this via `config/post-install.sh`.
- Native Claude Code memory stays **enabled** alongside it — they coexist by design.
- Optional: `/learn-codebase` front-loads a whole repo into memory (~5 min).
