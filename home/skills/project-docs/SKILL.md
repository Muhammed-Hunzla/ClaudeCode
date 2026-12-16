---
name: project-docs
description: The six-doc project standard (README, AGENTS.md, CHANGELOG, DECISIONS, ROADMAP, KNOWN_ISSUES), changelog discipline, where client files go, and repository hygiene (what stays out of Git, shared team config, staged-file checks). Use when writing or updating any of those docs, recording a decision or status, finishing work that changes behaviour, adding ignores, or preparing a commit.
---

# Project documentation and repository hygiene

The always-loaded `workflow.md` (Docs line) and `git-workflow.md` (Hygiene line) state the
must-dos; this is the full standard. Missing docs: `/bootstrap` (Codex: the `bootstrap` skill).

## The six docs — each answers one question and owns that answer

| File | Answers |
|---|---|
| `README.md` (root) | What is this? How do I run it? (human front door) |
| `AGENTS.md` (root) | How does an AI build/test/change it? |
| `CHANGELOG.md` (root) | What changed, when? (Keep a Changelog) |
| `docs/DECISIONS.md` or `docs/decisions/` | Why is it built this way? One ADR per decision (Context/Decision/Consequences) |
| `docs/ROADMAP.md` | What's planned / in progress / pending? |
| `docs/KNOWN_ISSUES.md` | What's broken or limited? |

- `.claude/CLAUDE.md` is only a thin pointer; Codex reads root `AGENTS.md`. Client-specific
  commands, agents and settings stay in client dirs; shared project skills go in
  `.agents/skills/` when supported. Never duplicate a shared rule to accommodate a second client.
- Existing repositories keep their established authoritative layout; never create a second copy
  elsewhere.
- **Living and single-source:** update docs as part of finishing work. Status lives only in
  ROADMAP, decisions only in DECISIONS. Use machine-readable headings, tables and markers
  (`[x]`/`[ ]`, `Shipped`/`In Progress`).
- **Changelog discipline:** add an entry only after the verify gate passes; one `- [Area] summary`
  line per change; a reversal is a new line naming the earlier entry's date. Doc-check flags
  format problems.
- Never leave template `<...>` placeholders as real state.

## Repository hygiene

- Keep generated AI evidence, machine-specific config, caches, transcripts, databases and
  personal memory out of Git: `.project-memory/` and `.ua/` (or legacy `.understand-anything/`)
  stay local.
- `.claude/`, `.codex/`, `.agents/` and AGENTS.md may hold shared team config: never
  blanket-ignore them (or `docs/`), remove tracked files, relocate docs or unstage an authorized
  team change. Keep repository conventions and the user's choices, including their own blanket
  ignore.
- **Hook-enforced:** the SessionStart guard adds precise ignores for generated settings, locally
  bootstrapped governance docs, graph data and credential files, skipping already tracked files.
  New local governance files get precise ignores. Sharing a generated doc later is a deliberate
  change that updates its ignore.
- Before any requested commit, inspect staged files; exclude personal state, real credentials,
  archives and machine paths; keep `.env.example` placeholders tracked. Gitignore does not
  untrack tracked files.
