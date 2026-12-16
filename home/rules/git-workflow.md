# Git Workflow

- Commit or push **only when the user asks**; approval for one commit is not standing approval.
- Never commit to the default branch (`main`/`master`); branch first: `feat/<short-desc>`, `fix/<short-desc>`, `chore/<short-desc>`.
- Commits: `type(scope): summary` (feat, fix, docs, refactor, test, chore), imperative, under ~70 chars; the body explains why. Follow repository attribution conventions; AI attribution names the active client/model truthfully, never hardcoding another assistant's identity.
- Use `gh` for PRs, issues and GitHub API calls. PR body: what changed, why, how it was tested; follow the repository template. Assistant attribution only when required or requested, and truthful.
- Force-push, history rewrites, deleting remote branches and publishing need confirmation for that specific action unless explicitly authorized.
- **Hygiene:** `.project-memory/`, `.ua/`, caches and personal state stay out of Git (the SessionStart guard adds precise ignores); never blanket-ignore or untrack shared `.claude/`, `.codex/`, `.agents/`, AGENTS.md or `docs/`. Before a requested commit, inspect staged files: no credentials, archives or machine paths; keep `.env.example` tracked. Details: the `project-docs` skill.
