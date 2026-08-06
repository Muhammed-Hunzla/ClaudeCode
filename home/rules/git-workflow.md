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
- End commit messages with the co-author line:

  ```
  Co-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>
  ```

## Pull requests
- Use `gh` for PRs, issues, and GitHub API calls.
- PR body: what changed, why, how it was tested. End with:

  ```
  🤖 Generated with [Claude Code](https://claude.com/claude-code)
  ```

## Irreversible / outward-facing actions
- Force-push, history rewrite, deleting remote branches, publishing: confirm with
  the user first unless explicitly authorized for that specific action.
