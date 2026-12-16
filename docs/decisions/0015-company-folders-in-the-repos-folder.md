# 0015: Company folders in the repos folder, per-repo personal notes, company-wide memory

Status: Accepted, 2026-12-15; amended 2026-12-15 (review 9 fixes). Amends ADR 0008 (layout and the personal space) and ADR 0014
(who may move a chat's binding).

## Context

The owner keeps every repository in one folder (`~/Documents/GitHub` on this machine) and
decided (2026-12-15) that a company's folder lives there too, holding that company's repos:
"the company folder needed to be github folder. And then repos related to that company will be
in company folder and all company repo can access other repos related to same company". For
personal work: "for the personal repos do not create the folder named personal. for the
personal repos keep everything inside that personal repo folder". ADR 0008 put personal notes
and people in `~/Work/Personal/`, and every company repo saw only its own memory.

Two gaps from the Task 7-8 review stayed open: an agent could write a project store or the
registry with `sqlite3` (or a script) and forge receipts or bindings (finding M5), and the MCP
and CLI `resolve_project` moved a chat's binding to any root the caller named.

## Decision

- **Work root.** The default stays `~/Work` (installer and other machines unchanged). A machine
  may set `work_root = "~/Documents/GitHub"` in `~/.project-context/config.toml` (a user
  action). A work root may hold company folders (a `.company` marker, exactly as before) and
  personal repos side by side. A personal repo directly in the work root is personal space and
  fully usable (CLI, MCP, hooks, memory). The work root itself stays refused by the CLI (every
  space can reach it) and is never enrolled (ADR 0014 container rule).
- **No Personal folder.** The personal space has no folder of its own. Each personal repo keeps
  its people files, notes and daily notes in its git-ignored `.project-memory/` (`people/`,
  `notes/`, `notes/daily/`); its people files are indexed into that repo only and its daily
  note lists only that repo. Companies keep the shared `<company>/people/`, `notes/` and
  `notes/daily/`. `spaces.notes_space` is the one place this is decided. `space new personal`
  creates nothing, and `space list` shows personal without a root folder. An old
  `<work root>/Personal` or `~/Work/Personal` is never created, moved or required; it stays
  walled from company sessions, and doctor's `legacy_personal` check reports (as advice, once)
  when its `people/` or `notes/` still hold files.
- **Company-wide memory.** For a session (or CLI/MCP folder) in a company space, per-prompt
  pointers, `search_context`/`search` and `fetch_evidence`/`fetch` also read the other
  registered repos whose root is inside the same company folder (`retrieval.company_siblings`,
  built on `space_projects`, the walls' own membership rule). Siblings are opened read-only, at
  the current schema only, at most 10 (the most recently written stores first; a notice counts
  the rest); a busy store is skipped after 50 ms with a notice. All siblings' memory items merge
  into one list that joins the reciprocal-rank fusion at half the weight of a local list, ties
  break local-first, and at most 2 of the 5 pointers come from siblings (amended 2026-12-15,
  review 9: one list per sibling let siblings crowd local memory out). The byte budget is
  unchanged; sibling titles start with `[<repo name>]` and their locators are
  `fetch:<project id>:<id>`, which `fetch_evidence` reads from that sibling only (a fetched
  sibling record's `source_event_ids` are qualified the same way).
  An id naming any other project is refused as an unknown project. A personal space never
  reads another repo's store, and no space reads another space's. Capture, extraction and
  every write stay in the session's own repo.
- **Moving a repo into a company.** `project-context space new <id> --name "<Company>"`, move
  the repo folder into the company folder, then `project-context register <new path>` from
  there. The store travels inside the repo and keeps its project id, so registration repoints
  the registry row; bindings are keyed by project id, so open chats follow the new root.
  A session still pinned to the personal space gets no pointers for the moved repo; start a new
  chat in the new folder.
- **Personal notes never travel into a company (amended 2026-12-15, owner decision on review 9).**
  Personal people files and notes live inside the repo, so a moved repo would carry them into
  the company folder, where every session of that company could read them. Registration
  (explicit or by a hook) refuses a repo inside a company folder whose `.project-memory/people`
  or `notes` hold files and prints the exact command that moves them out of the work root
  first: `mkdir -p ~/_personal-notes-moved/<repo>-<time> && mv <repo>/.project-memory/people
  <repo>/.project-memory/notes ~/_personal-notes-moved/<repo>-<time>/` (never another repo in
  the work root). Doctor's `company_personal_notes` check flags such repos (counts only).
  Moving a company repo out to personal carries its own store (company history) with it; that
  is the repo's own memory and is not refused.
- **Walls name every personal location (amended 2026-12-15, review 9).** A company's generated
  Claude deny rules (company `settings.json` and cabinet) and Codex permission profile name
  every other space, every walled folder and every personal location: each direct child of the
  work root that is not a company folder (files by exact path, folders with `/**`), and each
  registered personal project root outside the work root (never the work root, a company or one
  of their ancestors). The legacy `<work root>/Personal` entry is written only when that folder
  exists. `space_layout.wall_inputs` is the one source for the installer's wall writer and
  doctor. The walls are regenerated by install, `space new`, `register` and `retire` (of a
  personal root) and `space refresh`; a repo cloned or auto-enrolled later is reported by
  doctor's `wall_settings` check as stale walls until one of those runs.
- **Store writes (M5).** The command guard denies a shell write to a project-context database:
  any database file inside a `.project-memory` folder (or any database file after a `cd` into
  one, or with the payload cwd inside one), the registry and the `~/.project-context` state
  store. Writers' targets come from `shell_writes.targets`; `sqlite3` naming such a file is
  allowed only when every statement is a visible read (SELECT, EXPLAIN, WITH; under `-readonly`
  any statement except those that write other files, such as VACUUM INTO) and every dot command
  is on the read-only allowlist (`-readonly` never relaxes the dot commands: `.backup`,
  `.output`, `.shell` and the like still write files or run programs). An interpreter in the
  same pipeline as such a file is allowed only when the file is named by a
  `file:<store>?mode=ro` URI (`mode=ro` elsewhere in the command does not count). The
  `project-context` program itself is unaffected.
- **Resolve from MCP/CLI.** `Engine.caller_resolve` answers the MCP tool with the non-binding
  resolve unless every named root is the MCP server's own folder (`CLAUDE_PROJECT_DIR`, else its
  cwd, both fixed when the client starts it), which stands in for the session folder of ADR
  0014; a call naming no roots (an explicit reference, or the stored binding) binds as before.
  The CLI's `resolve` never binds (amended 2026-12-15, review 9): its folder is whatever an
  agent `cd`s into. `project-context bind` is the explicit verb.

## Consequences

- Hook latency with three siblings, measured in `test_prompt_hook_latency_with_three_siblings`
  (30 events each): about 100-118 ms without siblings and 111-126 ms with them, roughly
  +10 ms per prompt.
- Company repos can surface each other's decisions without copying them; a fact still lives in
  one repo's store, and forgetting it there removes it from every sibling's results. Other
  repos' logs can keep its qualified id (retrievals and show-once rows hold ids, never
  content) until they age out.
- Corrected 2026-12-15 per review 9: the first version of this ADR said the clients'
  outside-folder blocks kept personal repos from company sessions. For Codex's workspace-write
  fallback there is no such block, and for Claude it depends on `additionalDirectories`; the
  wall guard was the only path-specific barrier. The generated walls now name every personal
  location (Decision above). Codex's workspace-write fallback (used when permission profiles
  are rejected) still cannot deny reads, so there the wall guard remains the only barrier;
  doctor's `wall_settings` detail says when a company runs on it.
- `search_context` still compares bm25 scores across stores; equal scores keep local rows
  first. The per-prompt pointers use the down-weighted merged list above.
- The text guard limits of ADR 0008 apply to the store-write rule too: a path built at run time
  (a path held in a variable, or read by an interpreter from a file) is not seen.
