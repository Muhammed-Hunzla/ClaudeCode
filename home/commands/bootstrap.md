---
description: Bring the current project to the six-doc standard (README, AGENTS.md, CHANGELOG, DECISIONS, ROADMAP, KNOWN_ISSUES). Detects whether the project is new or existing and populates the docs accordingly. Never overwrites existing files.
---

# /bootstrap

Scaffold and populate the standard project docs in the current working directory.
The doc standard itself is the `project-docs` skill. Never overwrite existing docs; keep an
existing project's authoritative layout and never create a second copy in the default location.

## Step 1 — Classify
Look at the directory. Decide:
- **NEW** — empty / near-empty, no meaningful source or git history.
- **EXISTING** — real code already present.

State which one you detected before proceeding.

## Step 2 — Scaffold (both flows, additive only)
Use shared root `AGENTS.md` and `docs/` for a new project. For an existing
project, first locate the authoritative equivalents, including legacy `.claude/`
files; preserve them and do not create duplicates. Templates remain in the canonical
repository `templates/` directory (resolve the bootstrap skill symlink first).
The template source directory name does not determine the destination:

- `templates/README.md` → `README.md`
- `templates/claude/AGENTS.md` → `AGENTS.md`
- `templates/claude/CHANGELOG.md` → `CHANGELOG.md`
- `templates/claude/docs/{DECISIONS,ROADMAP,KNOWN_ISSUES}.md` → corresponding `docs/` files
- `templates/claude/CLAUDE.md` → optional `.claude/CLAUDE.md` thin router

Create only missing files. Adapt the router links to existing locations. Codex
reads root AGENTS.md directly and needs no duplicate guide. For newly generated
local-only governance files, add precise ignore entries before writing; preserve
tracked/team documents and never blanket-ignore `docs/` or client directories.

## Step 3a — If NEW  (decide → document → build)
1. Ask 2–3 questions: purpose, stack, audience, near-term goals.
2. Write **ADR-001** first = the initial stack/architecture choice (`docs/DECISIONS.md`).
3. Fill README (root) + `AGENTS.md` with the intended run/build/test commands.
4. `docs/ROADMAP.md` = the plan; leave CHANGELOG + KNOWN_ISSUES minimal.

## Step 3b — If EXISTING  (analyze → reconstruct → confirm)
Recover from the code; ask the user only for what code can't reveal.
1. **README (root) / `AGENTS.md`** ← manifest, scripts, entry points → real commands.
2. **`docs/ROADMAP.md`** ← `TODO`/`FIXME`, open issues, unfinished branches → in-progress/pending.
3. **`docs/KNOWN_ISSUES.md`** ← failing tests, `HACK`/`XXX`, obvious tech debt.
4. **`docs/DECISIONS.md`** ← significant choices visible in the code, each
   marked *(inferred — confirm)*.
5. **`CHANGELOG.md`** ← seed from `git log` / tags.
6. Ask 2–3 questions for intent/priorities/the *why* only.
7. Run the `doc-keeper` agent to audit the reconstruction (Codex, which has no agents: read
   `home/agents/doc-keeper.md` and perform its read-only audit yourself).

## Step 4 — Report
List which files were **created** vs **already existed**, and which still need the
user's input. Never leave raw `<...>` placeholders as if they were real state.
