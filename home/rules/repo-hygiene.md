# Repo Hygiene — `.claude/` stays local

`.claude/` is the **local AI workspace** for a project: Claude config, project-
specific skills/agents/commands, specs, and all the docs created for AI
understanding (AGENTS.md, CHANGELOG, DECISIONS, ROADMAP, KNOWN_ISSUES, the project
router). It is **for you and your AI — never pushed to the repo.**

## The rule
- **Only project files + `README.md` are committed and shared.** The README is the
  single shared doc at the repo root.
- **`.claude/` is always gitignored.** Every git project's `.gitignore` must exclude
  `.claude/`. The `gitignore-guard.sh` SessionStart hook adds it automatically if
  missing (it also guards secret files — see `secrets.md`), so this is enforced
  without thinking about it.
- Never `git add` anything under `.claude/`. If you catch `.claude/` staged, unstage
  it and make sure it's in `.gitignore`.

## Implications
- On a fresh clone, `.claude/` won't exist — that's expected. Run `/bootstrap` to
  regenerate the local docs/router from the code (see `project-onboarding.md`).
- The deep, structured knowledge (the six docs) is **local context that makes the AI
  effective on this project**; the README is what the outside world reads.
- Keep the README genuinely useful — since it's the *only* shared doc, it must stand
  on its own for a human landing on the repo.
