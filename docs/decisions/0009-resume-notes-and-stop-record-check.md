# 0009: Resume notes and a once-per-turn Stop record check

Status: Accepted, 2026-12-09.

A fresh session in either client should know exactly where the last one stopped. Each project keeps a resume note per branch in `.project-memory/resume/<branch>.md`. The note is git-ignored, mirrored into the store, and its last five versions are kept. The hook writes the header (branch, HEAD, time, client and session). The model writes the body: `Goal`, `Done`, `In flight`, `Next step`, `Exact commands` and `Open questions`. A session may not overwrite a note written by a newer session.

SessionStart emits a card of at most 2,000 characters, which fits both clients' limits. Its content depends on how the session started. On startup it shows the space, branch, note, uncommitted changes, open questions, health failures and the code-graph pointer. On resume it shows the next step and recent changes. After clear or compaction it shows the full note. A fork shows the parent's note.

At Stop, the record check runs after the verify gate (ADR 0007) and before the extraction gate. It sends the turn back once when source files changed and the resume note did not, or, when verification passed, the `- [area]` CHANGELOG line is missing. The second Stop passes with a visible warning, so the check can never trap a session. Docs-only and no-change turns are not checked, and the check is skipped when there is no git. Each completed turn is also logged without a model call, and the space's daily note is regenerated from that log.

We chose to block once rather than always block or only warn. One send-back makes the note reliable. Passing on the second Stop, with a visible warning, keeps failures visible without looping.
