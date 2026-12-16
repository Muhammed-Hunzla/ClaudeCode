# 0014: No container enrollment; nested projects take over; retire

Status: Accepted, 2026-12-15; amended 2026-12-15 (the MCP tool and the CLI move a binding only for their own folder: ADR 0015).

## Context

A chat opened in `~/Documents/GitHub` (a plain folder holding many git repositories, not a
repository itself) was auto-enrolled as a project. A repository inside it was not registered,
so every chat about that repository resolved to the folder's project and its memory mixed with
unrelated work. The user registered the repository by hand and rebound its chats by hand
(`project-context bind`), and approved an engine fix so it cannot recur.

## Decision

- **Container rule (`identity.container_reason`, the one definition).** A folder is a
  container when it is not a git work-tree root (`.git` is the only project marker the engine
  recognises; a `.project-memory` folder is not one) and either holds a git repository at most
  two levels below it, or is HOME, `~/Documents`, `~/Desktop`, `~/Downloads` or a filesystem
  root. The scan reads at most 200 entries per level, skips hidden folders and `node_modules`,
  and does not follow symlinks.
- **Auto-enrollment refuses containers.** The native adapter's enrollment of a fresh workspace
  (`hooks._resolve`) leaves a container chat projectless, exactly like a generated chat folder.
  Explicit `project-context register` (and the MCP `register_project`) still registers it, since
  that is deliberate, and adds a `warning` to the result (the CLI prints it on stderr).
- **Nested project takes over.** When a session is bound to project P and its session folder
  (the hook `cwd`, the client's project directory or Codex workspace root) lies in a registered
  project C whose root is below P's root, resolution rebinds the session to C (the innermost
  such project) and remembers P as the move's origin. The move follows the folder: while the
  folder stays inside P, the chat is bound to the innermost of P and its nested projects that
  holds it, so going back to P (outside C) returns the chat to P. A chat first bound to C never
  moves up to P; an unrelated binding, a folder outside P, an ambiguous move and an explicit
  project reference all keep the binding; binding the session to a project outside P's family
  ends the move. Corrected 2026-12-15: only the session folder moves a chat, never a write
  target or a path named in a shell command (review C1); the write gates use
  `resolve_project(..., bind=False)` and `owner_of(path)`, which write nothing.
- **`project-context retire <project> [--yes]`.** Without `--yes` it previews root, events,
  records, bound sessions, store size and registered projects inside the root. With `--yes` it
  refuses a store another session is writing (slim's write-lock probe), takes the store backup
  (`operations.backup`, refusing if it fails), removes the project's registry row and bindings
  in one registry transaction, then moves `<root>/.project-memory` to
  `<root>/_to_delete/project-memory-retired-<UTC time>` (creating `_to_delete/`, and adding
  `/_to_delete/` to the root's `.gitignore` only when the root is a git repository). If the move
  fails, the registry rows are put back. Nothing is deleted. Corrected 2026-12-15: the store
  used to move before the registry row went, and a non-repository root got a `.gitignore`
  (review M1, M3). `retire` is in `command_guard.REWRITING_COMMANDS` (agents are
  blocked from `--yes` like forget and slim; the preview stays allowed) and in
  `models.ADMIN_COMMANDS` (space-scoped, accepts `--any-space`, user only).
- **doctor `container_roots`** flags every registered root that matches the container rule,
  counting registered projects below it as well as git repositories, with the advice to preview
  `project-context retire <id>`.

## Consequences

Chats in a folder of repositories get no memory until the user opens one repository or
registers a project; that is the intended trade. Registering the same root again after a retire
creates a fresh project: the old identity file moved with the store. A retired store and its
backup stay under `_to_delete/` until the user removes them. A repository nested deeper than two
levels, or past the first 200 entries of a level, is not seen by the scan, so such a folder can
still be enrolled; doctor then flags it once the nested project is registered. Retire needs the
project root to exist (a moved root must be registered at its new path first).
