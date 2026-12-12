## Understand Anything

Use the installed Understand Anything skills for codebase discovery. The usage
and refresh policy lives in `home/rules/understand-anything.md`; follow that rule.
Keep generated graphs local and verify graph-derived conclusions against source.

## Shared project context

The client-neutral policy is `home/rules/project-context.md`; consult project
context on every prompt. Runtime operations and limits are documented in
`docs/PROJECT_CONTEXT.md`. The canonical package is `packages/project_context`.
Keep its archives, indexes, generated graphs and personal configuration out of Git.

## Spaces, continuity and health

Company work lives in `~/Work/<Company>/` (a `.company` marker) and is walled off from other
spaces and `~/Work/Personal` (ADR 0008); never work around a wall denial. Before stopping after
source changes, update the resume note `.project-memory/resume/<branch>.md`, and when
verification passed add a `- [area]` line to `CHANGELOG.md` (ADR 0009). While walls exist,
only the user or the `project-context` program changes `~/.project-context` (ADR 0010).
`project-context doctor` checks the environment, `project-context selftest` drives every hook,
and `./setup.sh --rehearse` practises an install. Details: `docs/PROJECT_CONTEXT.md`.
