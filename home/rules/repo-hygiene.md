# Repository hygiene

Keep generated local AI evidence, machine-specific configuration, caches,
transcripts, databases, and personal memory out of Git. Project archives and
context maps live under ignored `.project-memory/`; generated Understand Anything
code graphs under `.ua/` (or legacy `.understand-anything/`) stay local by default.

`.claude/`, `.codex/`, `.agents/`, and project AGENTS.md can contain intentionally
shared team configuration. Never automatically ignore those entire directories,
remove tracked files, relocate existing documentation, or unstage an authorized
team configuration change. Preserve repository conventions and deliberate user
choices, including an existing blanket ignore if the user added one.

The SessionStart guard adds precise default ignores for generated local settings,
standard locally bootstrapped governance docs, graph data, and credential files.
It skips already tracked local-document candidates. Bootstrap creates only
missing files and preserves existing authoritative documents. Sharing a generated
document later is a deliberate repository decision; update its ignore policy as
part of that authorized change.

Before any requested commit, inspect staged files and exclude personal state,
real credentials, archives, and machine paths. Keep safe `.env.example`
placeholders trackable. Gitignore does not remove files that are already tracked.
