## Understand Anything

Use the installed Understand Anything skills for codebase discovery (`/understand-chat`,
`/understand-explain`, `/understand-diff`, `/understand-dashboard`; Codex: the matching
`$understand` skills). The auto-mode line lives in `home/rules/principles.md` and the session
card drives it. Keep generated graphs local in `.ua/` (or legacy `.understand-anything/`) and
verify graph-derived conclusions against source. Analysis uses the session's own model and
costs tokens; respect exclusions and secret rules. The installer installs it from the
`upstream_sources` list in `config/clients/mcp.json` (or keeps an existing native plugin);
follow the upstream skills, keep them in the plugin (never duplicate them in this repository)
and never invent CLI equivalents. Corrected 2026-12-12: the `config/` marketplace and plugin
lists were removed with the legacy `--external-tools` path, per `scripts/install-environment.py`.

## Shared project context

The client-neutral policy is `home/rules/project-context.md`; consult project
context on every prompt. Runtime operations and limits are documented in
`docs/PROJECT_CONTEXT.md`. The canonical package is `packages/project_context`.
Keep its archives, indexes, generated graphs and personal configuration out of Git.

## Spaces, continuity and health

Company work lives in `<work root>/<Company>/` (a `.company` marker; the work root is `~/Work` or
a configured repos folder) and is walled off from other spaces and personal repos (ADRs 0008,
0015); never work around a wall denial. Before stopping after
source changes, update the resume note `.project-memory/resume/<branch>.md`, and when
verification passed add a `- [area]` line to `CHANGELOG.md` (ADR 0009). While walls exist,
only the user or the `project-context` program changes `~/.project-context` (ADR 0010).
`project-context doctor` checks the environment, `project-context selftest` drives every hook,
and `./setup.sh --rehearse` practises an install. Details: `docs/PROJECT_CONTEXT.md`.
