# Documentation Standard

Every project keeps living documents so any human or AI can understand it fast.
Each answers one question and owns that answer — no duplication.

**Clean-root layout:** only `README.md` sits at the project root; everything else
lives under `.claude/`, which Claude Code auto-loads. `.claude/CLAUDE.md` is a thin
project router that `@import`s AGENTS.md and links the rest.

**Shared vs local:** `.claude/` is **gitignored — local AI workspace, never pushed**
(see `repo-hygiene.md`). So the **README is the only shared doc**; the deep six-doc
context under `.claude/` exists to make the AI effective on this project, for you —
not for the repo. Keep the README strong enough to stand alone for a human.

| File | Answers | Format |
|---|---|---|
| `README.md` (root) | What is this? How do I run it? | human front door |
| `.claude/CLAUDE.md` | (router) auto-loaded context, points to the rest | thin index |
| `.claude/AGENTS.md` | How does an AI build/test/change it? | agent guide (open standard) |
| `.claude/CHANGELOG.md` | What changed, when? | [Keep a Changelog](https://keepachangelog.com) |
| `.claude/docs/DECISIONS.md` | Why is it built this way? | ADRs — one decision each (Context/Decision/Consequences) |
| `.claude/docs/ROADMAP.md` | What's planned / in progress / pending? | status lists |
| `.claude/docs/KNOWN_ISSUES.md` | What's broken or limited? | bugs, limitations, tech debt |

Project-specific skills/agents/commands, if any, also live under `.claude/`
(`.claude/skills/`, `.claude/agents/`, `.claude/commands/`) — never scattered at root.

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
