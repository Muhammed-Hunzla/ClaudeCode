# 0012: Code maps in auto mode

Status: Accepted, 2026-12-12.

Code maps (Understand Anything's `.ua/knowledge-graph.json`) were built only on request, so most
projects had none and the lookup's code-graph pointer source stayed empty. Understand Anything
can update a map incrementally after commits, but its trigger exists only in Claude Code.

Decision, at the user's choice ("for all the existing project and for the future new ones also";
"Yes, both Claude and Codex"; "Build each on first visit"; "Turn on git locally"):

- Every code project (at least 5 source files) keeps a code map in auto mode. The session card
  asks the session's own AI to build it on the first visit (`/understand --auto-update`), to turn
  auto mode on for an existing map, and, for Codex, to refresh a map older than HEAD.
- After a Codex commit, merge, cherry-pick or rebase, the PostToolUse hook points to Understand
  Anything's own incremental updater; Claude Code keeps the plugin's trigger.
- A folder without git cannot auto-update; the card asks the user before `git init`.

Consequences. Map builds and refreshes cost tokens from the active session (Claude or Codex); the
hooks only print instructions and never call a model. Projects without code get no notice.
Updates follow commits, so uncommitted work is mapped at the next commit. The rule
`understand-anything.md` no longer limits `--auto-update` to explicit requests.

Corrected 2026-12-12: the rule file `understand-anything.md` was removed; its auto-mode line now
lives in `home/rules/principles.md` (Context budget) and its maintenance policy in root
`AGENTS.md`, per the rules refactor; the decision is unchanged.
