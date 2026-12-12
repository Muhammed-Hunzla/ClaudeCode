# Repository hygiene

- Keep generated AI evidence, machine-specific config, caches, transcripts, databases and personal memory out of Git: `.project-memory/` and `.ua/` (or legacy `.understand-anything/`) stay local.
- `.claude/`, `.codex/`, `.agents/` and AGENTS.md may hold shared team config: never blanket-ignore them, remove tracked files, relocate docs or unstage an authorized team change. Keep repository conventions and the user's choices, including their own blanket ignore.
- **Hook-enforced:** the SessionStart guard adds precise ignores for generated settings, locally bootstrapped governance docs, graph data and credential files, skipping already tracked files. Sharing a generated doc later is a deliberate change that updates its ignore.
- Before any requested commit, inspect staged files; exclude personal state, real credentials, archives and machine paths; keep `.env.example` placeholders tracked. Gitignore does not untrack tracked files.
