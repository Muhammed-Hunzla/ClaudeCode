# ADR 0005: Shared project documentation

Date: 2026-10-29
Status: accepted by the user

## Decision

Use the shared documentation layout defined in `home/rules/documentation.md` for
new projects. Both coding clients use root AGENTS.md and shared docs; Claude's
project file is a thin pointer. Preserve existing authoritative project layouts.
The bootstrap workflow maps the existing template sources to these destinations;
the legacy template source folder name does not dictate the generated layout.

## Consequences

Existing project files are not relocated, overwritten, or duplicated. Local-only
generated files get precise ignore entries; intentionally shared documentation
keeps its existing repository policy. Client-specific configuration remains in
its corresponding client directory.

Corrected 2026-12-12: `home/rules/documentation.md` was folded into the on-demand
`home/skills/project-docs/SKILL.md` (full standard) and the Docs line of
`home/rules/workflow.md`, per the rules refactor; the decision is unchanged.
