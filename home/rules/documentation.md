# Documentation Standard

Every project keeps living documents so any human or AI can understand it fast.
Each answers one question and owns that answer — no duplication.

**Default shared layout:** `README.md`, `AGENTS.md` and `CHANGELOG.md` at the
project root; decisions, roadmap and known issues under `docs/`. Both clients use
these authoritative files. `.claude/CLAUDE.md` is only a thin pointer to them;
Codex discovers the root `AGENTS.md` directly. Keep client-specific settings in
their client directories. Preserve established layouts in existing repositories.

**Shared vs local:** preserve the repository's established authoritative docs.
New locally bootstrapped governance files default to precise ignore entries;
`.claude/` may also contain intentionally shared team configuration and is never
blanket-ignored automatically. The README remains the human front door; deliberate
team documentation can remain shared in its existing location. See
`repo-hygiene.md` for generated-state and staged-file policy.

| File | Answers | Format |
|---|---|---|
| `README.md` (root) | What is this? How do I run it? | human front door |
| `.claude/CLAUDE.md` | (router) auto-loaded context, points to the rest | thin index |
| `AGENTS.md` | How does an AI build/test/change it? | agent guide (open standard) |
| `CHANGELOG.md` | What changed, when? | [Keep a Changelog](https://keepachangelog.com) |
| `docs/DECISIONS.md` | Why is it built this way? | ADRs — one decision each (Context/Decision/Consequences) |
| `docs/ROADMAP.md` | What's planned / in progress / pending? | status lists |
| `docs/KNOWN_ISSUES.md` | What's broken or limited? | bugs, limitations, tech debt |

Use `.agents/skills/` for shared project skills when supported; keep client-specific
commands, agents and settings in the appropriate client directory. Do not duplicate
a shared rule to accommodate a second client.

## Rules
- **Living, not aspirational.** These describe current reality and are updated as
  part of finishing work — not written once and abandoned. A stale doc misleads.
- **Single source of truth.** Status lives in ROADMAP only; decisions in DECISIONS
  only. Never restate the same fact in three files — it will drift.
- **One decision per ADR.** Never bundle unrelated decisions into one record.
- **Machine-readable.** Consistent headings, tables, and status markers
  (`[x]`/`[ ]`, `Shipped`/`In Progress`) so both humans skim and agents parse.

## When to bootstrap
Run `/bootstrap` in a new project to drop these six files from templates.
Populate them from the actual code + a short chat with the user — don't leave
template placeholders sitting as if they were real state.
