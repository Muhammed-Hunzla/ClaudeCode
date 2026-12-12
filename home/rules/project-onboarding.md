# Project onboarding

Bring any project to the `documentation.md` standard; never overwrite existing docs. Step by step: the `/bootstrap` command (Claude) or `bootstrap` skill (Codex).

- **Classify by looking:** NEW (empty or near-empty, no real code) or EXISTING (source code and git history).
- **NEW (decide → document → build):** ask 2–3 questions (purpose, stack, audience, near-term goals); create the missing docs from the templates; write ADR-001 (initial stack/architecture) first; fill README and AGENTS.md with real commands as they appear; ROADMAP is the plan; CHANGELOG and KNOWN_ISSUES start empty.
- **EXISTING (analyze → reconstruct → fill gaps):** scaffold only missing docs; README/AGENTS ← manifest, scripts, entry points; ROADMAP ← TODO/FIXME, open issues, unfinished branches; KNOWN_ISSUES ← failing tests, HACK/XXX, debt; DECISIONS ← visible choices marked *(inferred — confirm)*; CHANGELOG ← git log/tags. Ask only for intent, priorities and the why (2–3 questions), then run the `doc-keeper` agent to audit.
- Keep an existing project's authoritative layout; don't create a second copy in the default location.
- Afterwards docs are living; never leave `<...>` placeholders as real state.
