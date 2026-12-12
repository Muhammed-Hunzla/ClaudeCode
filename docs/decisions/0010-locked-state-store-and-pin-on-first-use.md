# 0010: Locked state store and pinning on first use

Status: Accepted, 2026-12-10.

A session's space (ADR 0008) is recorded as a pin in the state store, `~/.project-context/spaces.sqlite`. The store also holds `config.toml` (which can move the work root), `context-off` and `health.json`. If a session could edit these files, it could re-pin itself into another company or move the wall. A session that started without a pin also needs a space before its first tool call can be checked.

At the user's choice ("Lock it + note on first use"), the wall guard does three things while any wall exists:

- **Locked state store.** Tool calls and shell commands may not write, move or delete anything under `~/.project-context`. Only the `project-context` program changes it. Reads follow the normal wall rules. The denial message says why and names the store.
- **Pin on first use.** A session with no pin is pinned on its first tool call, from Claude Code's `CLAUDE_PROJECT_DIR` or else from the payload `cwd`. A call with neither is denied rather than pinned as personal. The guard never falls back to the working folder without pinning it.
- **Damaged pins seal the session.** An unreadable pin becomes the sealed space `invalid:pin-corrupt`. That session may use only scratch folders, and its memory reads see no project. A pin store that is busy or unreadable denies the call (a retry may succeed); a damaged pin never clears by itself.

While no wall exists, nothing is pinned and the store is not locked.

Consequences. Creating `~/.project-context/context-off`, editing `config.toml` or removing a damaged pin is a user action by design: an agent asked to do it is denied and should ask the user. A session can still change its working folder, but its space stays the one it pinned. The lock is a path check in the guard (ADR 0007), so the limits of a text guard in ADR 0008 apply to it too.
