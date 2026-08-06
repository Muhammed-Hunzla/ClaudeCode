# Project Onboarding

How to bring any project to the doc standard. **Clean-root layout:** only
`README.md` at the project root; everything else under `.claude/`:
`.claude/CLAUDE.md` (router), `.claude/AGENTS.md`, `.claude/CHANGELOG.md`,
`.claude/docs/{DECISIONS,ROADMAP,KNOWN_ISSUES}.md`. The docs are the same either
way — what differs is how you populate them. **Never overwrite an existing doc.**

## First, classify the project
- **NEW** — empty or near-empty repo, no meaningful code yet.
- **EXISTING (mid-project)** — real code already present, docs missing or stale.

Decide by looking: is there source code and git history, or not?

## Flow A — NEW project  (decide → document → build)
1. Ask the user 2–3 questions only: purpose, stack, audience, near-term goals.
2. Scaffold from `~/.claude/templates/` into the clean-root layout: `README.md` at
   root, the rest into `.claude/` (including the `.claude/CLAUDE.md` router).
3. Write **ADR-001** first — the initial stack/architecture choice anchors the rest.
4. Fill README + AGENTS.md with the real run/build/test commands as they come to exist.
5. ROADMAP = the plan; CHANGELOG and KNOWN_ISSUES start empty and grow.

## Flow B — EXISTING project  (analyze → reconstruct → fill gaps)
Recover the truth from the code; ask the user only for what code can't reveal.
1. Scaffold **only the missing** docs — never touch ones that already exist.
2. **README / AGENTS.md** ← read manifest, scripts, entry points → real commands.
3. **ROADMAP** ← harvest `TODO`/`FIXME`, open issues, unfinished branches into
   "in progress / pending."
4. **KNOWN_ISSUES** ← failing tests, `HACK`/`XXX` markers, obvious tech debt.
5. **DECISIONS** ← reconstruct significant choices visible in the code as ADRs,
   each marked *(inferred — confirm)* until the user validates it.
6. **CHANGELOG** ← seed from `git log` / tags.
7. Ask the user only for intent, priorities, and the *why* behind decisions —
   2–3 questions, not an interview.
8. Run the `doc-keeper` agent to audit the reconstruction against the code.

## Keep the root clean (both flows)
Only `README.md` belongs at the project root. Put all other config and docs —
and any project-specific skills/agents/commands — under `.claude/`.

## After onboarding (both flows)
Docs are **living**: update them as part of finishing work, never as an afterthought.
Never leave raw template placeholders (`<...>`) sitting as if they were real state.
