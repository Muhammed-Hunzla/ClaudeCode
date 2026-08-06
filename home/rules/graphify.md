# Graphify — codebase knowledge graph

[Graphify](https://graphify.com) is an installed local tool that parses a codebase
with tree-sitter (36 languages) into a **knowledge graph** — typed nodes and edges
Claude can traverse. It ships the `/graphify` skill plus a CLI, and outputs an
interactive HTML map, a markdown key-node report, and JSON. Fully local (Apache-2.0).

**Purpose: understand everything.** Use the graph to grasp structure, trace
architecture, and find impact/relationships instead of blindly grepping files.

## When to build / refresh — aggressive policy
Keep the map true to the code. Build or rebuild with `/graphify .`:
- **On onboarding** any unfamiliar codebase — build the graph *first*, before deep
  work. This is the reconnaissance step of `project-onboarding.md` Flow B.
- **After most non-trivial structural changes** — new modules, moved files,
  changed dependencies, renamed symbols, added routes/services.
- **Before starting a sizable feature** — so planning traverses a current graph.
- After a rebuild, briefly note what changed structurally if it matters.

Skip a rebuild only for trivial, non-structural edits (typos, comments, formatting).

## How to use it
- Prefer graph traversal / `/graphify` tools over broad `grep`/`glob` sweeps for
  "where is X used", "what depends on Y", "how does Z flow" — it's cheaper and truer.
- The HTML map is the shareable "understand everything" artifact for humans.

## Key vs no-key (important)
Graphify does local AST parsing for **code** with no key. Semantic extraction of
**non-code files** (markdown, docs) needs an LLM key (GEMINI/ANTHROPIC/OPENAI/…),
which is NOT the same as Claude Code's subscription auth.
- **Default: `graphify . --code-only`** — fully local, no key, nothing leaves the
  machine. Use this unless docs coverage is specifically wanted.
- **Full graph (includes docs):** set an API key in the environment, then
  `graphify .` without `--code-only`.

Output lands in `<project>/graphify-out/` (graph.json, analysis, HTML map, report).
It is generated — add `graphify-out/` to the project's `.gitignore` (commit the HTML
map deliberately only if you want to share the visual).

## How it fits the system
- **Graph = machine map; docs = human narrative.** Graphify complements the six-doc
  standard (`documentation.md`), it doesn't replace `ARCHITECTURE`/`DECISIONS` prose.
- **Onboarding:** building the graph is part of understanding an existing project.
- **Cost:** parsing is local and cheap; the aggressive rebuild cadence is affordable
  because it avoids the far more expensive explore-agent file scans.
