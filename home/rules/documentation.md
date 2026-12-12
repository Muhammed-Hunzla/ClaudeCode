# Documentation standard

Every project keeps living docs; each answers one question and owns that answer.

| File | Answers |
|---|---|
| `README.md` (root) | What is this? How do I run it? (human front door) |
| `AGENTS.md` (root) | How does an AI build/test/change it? |
| `CHANGELOG.md` (root) | What changed, when? (Keep a Changelog) |
| `docs/DECISIONS.md` or `docs/decisions/` | Why is it built this way? One ADR per decision (Context/Decision/Consequences) |
| `docs/ROADMAP.md` | What's planned / in progress / pending? |
| `docs/KNOWN_ISSUES.md` | What's broken or limited? |

- `.claude/CLAUDE.md` is only a thin pointer; Codex reads root `AGENTS.md`. Client-specific commands, agents and settings stay in client dirs; shared project skills go in `.agents/skills/` when supported. Never duplicate a shared rule to accommodate a second client.
- Existing repositories keep their established authoritative layout; never create a second copy elsewhere.
- **Living and single-source:** update docs as part of finishing work. Status lives only in ROADMAP, decisions only in DECISIONS. Use machine-readable headings, tables and markers (`[x]`/`[ ]`, `Shipped`/`In Progress`).
- **Changelog discipline:** add an entry only after the verify gate passes; one `- [Area] summary` line per change; a reversal is a new line naming the earlier entry's date. Doc-check flags format problems.
- New local governance files get precise ignores; never blanket-ignore `.claude/` or `docs/` (`repo-hygiene.md`). Create missing docs with `/bootstrap`; never leave template placeholders as real state.
