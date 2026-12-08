# Understand Anything — codebase knowledge graph

[Understand Anything](https://github.com/Egonex-AI/Understand-Anything) supplies
codebase analysis, interactive graphs, explanations, and guided tours. Install it
through the marketplace and plugin lists in `config/`; keep upstream skills in
the plugin rather than duplicating them in this repository.

## When to build / refresh
- On onboarding an unfamiliar codebase, build the graph before deep work.
- After non-trivial structural changes (modules, moved files, dependencies,
  renamed symbols, routes, or services), refresh the graph.
- Before a sizable feature, ensure the graph reflects current source.
- Skip refreshes for trivial non-structural changes. Note meaningful structural
  changes after a refresh.

## How to use it
- `/understand` builds the graph and performs incremental updates by default.
- `/understand-chat <question>` explores architecture and relationships.
- `/understand-explain <file or function>` provides focused explanations.
- `/understand-diff` inspects the impact of current changes.
- `/understand-dashboard` opens the interactive visual map.
- In Codex use the corresponding `$understand` skill names instead of slash commands.
- Prefer the current graph for discovery, then verify conclusions in source.
  Follow the upstream skill for execution; do not invent CLI equivalents.

## Data, privacy, and cost
Output lives in `.ua/`, or `.understand-anything/` when that legacy directory
already exists. Ignore generated data in git unless deliberately sharing it.
Analysis combines parsing with the host's configured AI model and consumes tokens;
it is not guaranteed local-only or zero-cost. Respect project exclusions and
secret-handling rules. Use incremental updates rather than unnecessary full rebuilds.
Auto-update hooks are optional; use `/understand --auto-update` only when requested.

## How it fits the system
The graph supports the Understand phase of `workflow.md` and complements the
project documentation standard. It is an index, not a source of truth, and does
not replace human-readable decisions or architecture documentation.
