# Understand Anything — codebase knowledge graph

- Code maps run in auto mode in every code project: when the session card says so, build one once (`/understand --auto-update`; Codex: the `$understand` skill) and refresh it after commits by following the card (incremental). For a folder without git, ask the user before `git init`.
- Use it for discovery before repository-wide search: `/understand-chat`, `/understand-explain`, `/understand-diff`, `/understand-dashboard` (Codex: the matching `$understand` skills). It is an index, not a source of truth — verify conclusions in source.
- Output stays local in `.ua/` (or legacy `.understand-anything/`), ignored unless deliberately shared. Analysis uses the session's own model and costs tokens; respect exclusions and secret rules.
- Install through the `config/` marketplace and plugin lists; follow the upstream skills, keep them in the plugin (never duplicate them in this repository) and never invent CLI equivalents.
