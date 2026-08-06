---
description: Bring the current project to the six-doc standard (README, AGENTS.md, CHANGELOG, DECISIONS, ROADMAP, KNOWN_ISSUES). Detects whether the project is new or existing and populates the docs accordingly. Never overwrites existing files.
---

# /bootstrap

Scaffold and populate the standard project docs in the current working directory.
Follows the `project-onboarding.md` rule.

## Step 1 — Classify
Look at the directory. Decide:
- **NEW** — empty / near-empty, no meaningful source or git history.
- **EXISTING** — real code already present.

State which one you detected before proceeding.

## Step 2 — Scaffold (both flows, additive only)
Keep the project root clean: **only `README.md` at root; everything else in
`.claude/`.** Copy from `~/.claude/templates/`, creating a file **only if it
doesn't exist**:
- root: `README.md`  (from `templates/README.md`)
- `.claude/`: `CLAUDE.md` (router), `AGENTS.md`, `CHANGELOG.md`  (from `templates/claude/`)
- `.claude/docs/`: `DECISIONS.md`, `ROADMAP.md`, `KNOWN_ISSUES.md`  (from `templates/claude/docs/`)

Never overwrite a file that's already there. Any project-specific skills/agents/
commands you create also go under `.claude/`, not at root.

## Step 3a — If NEW  (decide → document → build)
1. Ask 2–3 questions: purpose, stack, audience, near-term goals.
2. Write **ADR-001** = the initial stack/architecture choice (`.claude/docs/DECISIONS.md`).
3. Fill README (root) + `.claude/AGENTS.md` with the intended run/build/test commands.
4. `.claude/docs/ROADMAP.md` = the plan; leave CHANGELOG + KNOWN_ISSUES minimal.

## Step 3b — If EXISTING  (analyze → reconstruct → confirm)
Recover from the code; ask the user only for what code can't reveal.
1. **README (root) / `.claude/AGENTS.md`** ← manifest, scripts, entry points → real commands.
2. **`.claude/docs/ROADMAP.md`** ← `TODO`/`FIXME`, open issues, unfinished branches → in-progress/pending.
3. **`.claude/docs/KNOWN_ISSUES.md`** ← failing tests, `HACK`/`XXX`, obvious tech debt.
4. **`.claude/docs/DECISIONS.md`** ← significant choices visible in the code, each
   marked *(inferred — confirm)*.
5. **`.claude/CHANGELOG.md`** ← seed from `git log` / tags.
6. Ask 2–3 questions for intent/priorities/the *why* only.
7. Optionally invoke the `doc-keeper` agent to audit the reconstruction.

## Step 4 — Report
List which files were **created** vs **already existed**, and which still need the
user's input. Never leave raw `<...>` placeholders as if they were real state.
