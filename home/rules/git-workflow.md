# Git Workflow

## Branching
- Never commit directly to the default branch (`main`/`master`). Branch first.
- Branch names: `feat/<short-desc>`, `fix/<short-desc>`, `chore/<short-desc>`.

## Commits
- Commit or push **only when the user asks.** Approval to commit one thing is not
  standing approval for the next.
- Conventional format: `type(scope): summary` — types: feat, fix, docs, refactor,
  test, chore.
- Keep the summary imperative and under ~70 chars. Body explains *why*, not *what*.
- Follow repository attribution conventions. Any AI attribution must identify the
  active client/model truthfully; never hardcode another assistant's identity.

## Pull requests
- Use `gh` for PRs, issues, and GitHub API calls.
- PR body: what changed, why, and how it was tested. Follow the repository template.
  Include assistant attribution only when required or requested, and make it truthful.

## Irreversible / outward-facing actions
- Force-push, history rewrite, deleting remote branches, publishing: confirm with
  the user first unless explicitly authorized for that specific action.
