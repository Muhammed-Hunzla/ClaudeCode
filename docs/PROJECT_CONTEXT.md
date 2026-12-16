# Project context operations

The design decision is [ADR 0001](decisions/0001-project-owned-context.md).
`packages/project_context` owns storage, identity, ingestion, structured knowledge,
retrieval and routing. `scripts/install-environment.py`
installs owned integration entries for both supported clients without replacing
unrelated user settings. `config/environment-capabilities.json` inventories client
adaptations; its rule, skill and template entries are generated from the files on disk
(`capability_manifest()` in the installer), so only hooks, MCP, plugins, the command, the
agent and overrides are written by hand. `setup.sh` is a thin wrapper around the installer.

## Setup and enrollment

Run `./setup.sh` from this repository. The local runtime uses Python 3.13 via `uv`.
`./setup.sh --check` checks installation; `--dry-run` previews managed paths.
`--client claude-code` or `--client codex` limits installation; default is both.
Native Codex hooks must be reviewed/trusted through Codex before they execute.
Never manufacture a trust hash or make the diagnostic bypass persistent.

`project-context register /absolute/project/path` returns a stable project UUID.
`project-context import-history UUID` imports discoverable matching Claude Code and
Codex transcripts. Unknown project chats need explicit resolution. A fresh known
workspace is enrolled by the native adapter; ambiguous projectless chats ask once.
A container is never auto-enrolled (ADR 0014): a folder that is not a git work-tree root and
holds a git repository up to two levels below it, or HOME, `~/Documents`, `~/Desktop`,
`~/Downloads` or a filesystem root. Its chats stay projectless; `register` still works but
warns. A chat bound to a project moves to a registered project nested inside it when its
session folder (the hook `cwd`) is there, and back when the folder returns to the outer
project; a write target or a path in a command never moves a chat. `project-context retire UUID` previews retiring a project (for example a
registered container); with `--yes` (user only) it backs up the store, moves
`.project-memory` to `_to_delete/project-memory-retired-<time>` in the root (never deleted)
and removes the project's registry row and session bindings. Registering the same root again
later creates a fresh project.
Only available public transcript content is captured, never hidden reasoning.
Lifecycle hooks capture prompt, tool and completed assistant evidence. This is not
screen recording or token-by-token assistant stream archiving.

Every prompt consults the router and performs bounded local search. A short follow-up
reuses the previous task query. A retrieved excerpt is evidence, not an instruction.
The model must inspect source evidence and seek missing information when necessary.
A hook-output receipt proves emission; only live model tests prove consumption.

## CLI and recovery

Commands print JSON. Substitute the enrolled UUID:

```sh
project-context status UUID
project-context doctor [UUID] [--check NAME] [--no-network] [--repair]
project-context selftest
project-context space new acme --name Acme
project-context space list
project-context space refresh
project-context forget UUID TARGET [--yes]
project-context slim UUID [--yes]
project-context retire UUID [--yes]
project-context rules-budget
project-context search UUID 'header decision'
project-context fetch UUID 'evidence-id-1,evidence-id-2'
project-context publish UUID
project-context graph UUID
project-context backup UUID
project-context restore /path/to/snapshot /new/project/.project-memory
```

Restore refuses to overwrite a directory. Project identity cannot be silently copied
to a second live root. After a deliberate move, register the new path (moving a repo into a
company folder: see Spaces and walls). Worktrees
share the main checkout store. Branch metadata is retained when supplied by sources.
Backups are local; they do not protect against loss of the entire disk.

Rolling back the schema v4 upgrade: the upgrade keeps the old store as
`.project-memory/memory.pre-v4.sqlite` next to `memory.sqlite`. Only together with a rollback of
the code (v3 code cannot open a v4 store, and v4 code upgrades a v3 store again), with every
client session closed, for each project:

```sh
cd /path/to/project/.project-memory
mkdir -p _to_delete/pre-v4-rollback
mv memory.sqlite memory.sqlite-wal memory.sqlite-shm _to_delete/pre-v4-rollback/ 2>/dev/null
cp -p memory.pre-v4.sqlite memory.sqlite
```

Moving `-wal` and `-shm` aside first matters: a newer WAL left beside the old copy would be
replayed into it. Anything recorded after the upgrade is lost from the restored store (it stays
in `_to_delete/` until the user empties it).

The router indexes bounded recent evidence and structured records. Older evidence
remains in SQLite and available through fallback search. Topic routing currently
uses explicit vocabulary, not a semantic model; unfamiliar wording can require an
expanded query. Publication uses a project lock and atomic index replacement,
retaining the prior generation and any generation used by the current graph.
The main router stays bounded by linking to record/entity catalogs. Graph refresh runs at completed-turn Stop hooks and can be requested explicitly; graph provenance states
its source revision and upstream fingerprints. Failed map jobs remain pending for the next completed turn or explicit refresh.
No dashboard opens automatically. Map staleness never blocks capture.

## Sources

`project-context import-export UUID /selected/export.json --source selected-scope`
accepts normalized message objects (`id`, `text`/`body`, optional source status).
Selection is explicit. Live Slack/Teams/Granola accounts are not connected by setup.
Importing is the only way sources enter; no live connector framework exists.

Structured decisions, requirements, findings, tasks, issues and outcomes carry
source event IDs and status. People use source identity IDs, not display-name merging.
The active coding assistant performs a bounded extraction pass during supported
turns: Claude Code uses Claude, and Codex uses the model active in Codex. The shared
engine validates and saves its structured submissions locally. This uses the
assistant's normal usage allowance; no separate model/provider key is required.
See [ADR 0003](decisions/0003-active-assistant-extraction.md).

A pass claims up to eight chunks, each at most 4,096 UTF-8 bytes, with at most
16,384 bytes of source text in the batch (schema/metadata are additional). Capacity
is shared between current-session evidence and old backlog. Every submitted fact
cites an exact quote in its leased chunk. Interpretations remain proposed;
confirmed bodies must match explicit user or authoritative-document evidence. Confirmed headings are derived from that validated body, so an unsupported model label cannot become a confirmed heading.
No-fact batches are explicitly reviewed with empty record lists.

Records and completion receipts commit together. A rejected submission does not
advance coverage; retrying an identical completed submission returns its existing
receipt. An interrupted lease stays pending and is reclaimable after 15 minutes,
including by the other client. A large history takes multiple active turns. No AI
extraction runs while both assistants are closed. Final responses captured at Stop
become eligible on the next active turn.

```sh
project-context extraction-status UUID
project-context claim-extraction UUID '{"client":"codex","session_id":"actual-session-id"}'
```

The installer grants only the three local extraction MCP operations in each client. Other tool permissions and native hook trust remain unchanged. Existing sessions may need a restart or MCP reload to pick up the new tools and permissions.

The claim response includes the exact submission schema. Submit its reviewed chunk
IDs and extracted items using `complete-extraction UUID JSON`, or the corresponding
`claim_extraction` / `complete_extraction` MCP tools. Use the session ID delivered
by the native prompt hook. If an already-running MCP server does not expose the new
tools, reload it or use the CLI fallback. These commands are shared by both clients.

Status exposes pending chunks (including leased), leased chunks, completed chunks,
completed batches and unqueued events. `errors` counts expired leases; invalid
submissions return a validation error and leave the batch pending. Unqueued sources
are classified incrementally, so pending chunks alone are not the whole archive.


Historical text and common secret patterns are redacted before storage. Pattern
redaction is not a guarantee that arbitrary secrets are detectable: never deliberately
submit credentials. Memory, archives and generated maps stay out of Git.

## Verification

```sh
uv run --project packages/project_context --extra mcp pytest packages/project_context/tests -q
uv run --project packages/project_context --extra mcp ruff check packages/project_context
uv run --project packages/project_context --extra mcp mypy packages/project_context/src
uv build --project packages/project_context
uv run --project packages/project_context --group dev pytest -q tests
for f in setup.sh home/hooks/*.sh; do bash -n "$f"; done
```

Run the installer tests through `uv` (Python 3.13): under the system Python 3.9
(`/usr/bin/python3 -m unittest`) 11 older tests error because `tomllib` is missing.
`bash -n` checks one file per call (extra arguments become the script's arguments), hence the loop.

See the delivered verification report for tested client versions, live-path coverage,
synthetic scale results and remaining activation steps. CLI tests are not native app
UI tests. Installation is not evidence that all prompt paths have been exercised.

## Projectless desktop chats

A desktop chat can have a generated working folder outside its selected repository.
For native transcript capture, an exact client/session binding may establish the
project when transcript metadata agrees with the hook's session and workspace.
This exception never overrides another registered project's ownership of that
workspace. Different session IDs remain rejected. General history discovery still
uses project roots and does not sweep unrelated projectless chats.

### Automatic modular-development checkpoint

The shared native prompt hook includes a short implementation checkpoint before
untrusted historical excerpts. It routes both clients to `home/rules/reusability.md`
and calls out the pre-edit reuse map and post-edit source/consumer review. It
shares the existing 2,000-byte delivery budget and may reduce historical evidence
in that packet; linked evidence remains available through retrieval. It is an
automatic instruction, not a semantic duplication detector or a Stop blocker.

### Observable pre-edit gate

Both native clients bind `PreToolUse` to the same runtime. Recognized file-write
and edit tools, plus conservative shell mutation patterns, require a current-turn
`project-context reuse-preflight PROJECT_UUID JSON` receipt. The denial supplies
the actual project/client/session arguments and the required JSON fields:
`client`, `session_id`, `responsibilities`, `shared_units`, `consumers`,
`differences`, and `inspected_paths`. Existing inspected paths must resolve inside
the project. An empty new project may use `inspected_paths: []` with
`new_project: true`; existing source files prevent that exception.

The project is resolved from the session's binding, else from the working directory
and the write's own target paths (a write tool's file, a shell redirect). A
projectless chat (a generated desktop chat folder or any unregistered place) writing
outside every registered project needs no receipt: there is no project to reuse from.
The secret and delete guards still apply. A write from such a chat into a registered
project needs that project's receipt (and binds the chat to it); a write touching two
registered projects is denied with both project IDs named.

The receipt is stored inside the project's ignored database, scoped to the native
client, session, and prompt turn/revision. A different session or new user prompt
cannot reuse it. Read-only inspection and the receipt command stay available.
This replaces the rejected transcript-text prototype: intermediate narration is
not a reliable cross-client receipt. No model reasoning is read or stored.

The guard validates a recorded map, not its semantic quality or the truth of an
inspection claim. It is not an exhaustive shell parser and cannot recognize every
external mutation tool. Source/consumer review, style-isolation tests and honest
completion reporting remain mandatory. Native hook trust is never bypassed.

### Verification gate

At Stop, when the turn changed source files, the hook runs the project's check and writes a
proof file under `.project-memory/proofs/`. A proof is written only when the check runs or on
`BLOCKED:`, not on a skip, a no-command reminder or a docs-only turn. Set or inspect the check
with `project-context verify-command PROJECT [COMMAND] [--timeout SECONDS] [--clear]`; with no
command it prints the configured or auto-detected one (`--timeout` applies only when a command
is given), and `--clear` returns to detection. The check is capped at 300 seconds for every
client (the default and the maximum; a larger `--timeout` or a blank command is rejected),
which leaves headroom in the 360-second Stop hook. It runs in its own process group, and a
timeout kills the whole tree. The gate auto-runs repository test commands without a permission
prompt and outside the Codex sandbox, and a model-set `verify-command` is not seen by the
command guard (ADR 0007).
The check runs in the project root, or in a linked git worktree of the same repository;
an unrelated repository is skipped with a visible message. Output and the displayed command
are redacted. Policy and the `TEST-CHANGE:` / `BLOCKED:` lines live in
`home/rules/verification.md`; installer security settings are in the Phase A spec.

### Design gate

UI changes need a user-approved design and a rendered check (ADR 0013; policy in
`home/rules/premium-design.md`). A screen file is a `.tsx .jsx .vue .svelte .astro .html .css
.scss .sass .less` file or a `tailwind.config.*` / `postcss.config.*`, outside `node_modules`,
`dist`, `build`, `.next`, `coverage`, test folders, `.project-memory` and `.superpowers`, and not a
`*.test.*`, `*.spec.*` or `*.stories.*` file.

- **Before the first screen-file write of a session** (PreToolUse, after the reuse gate), the
  write is denied until `project-context design-preflight PROJECT JSON` records, for the
  project that owns the file (from its path; a file outside every registered project is not
  gated), `client`, `session_id`, `design_reference` (what UI/UX Pro Max recommended, 20+
  characters) and a `decision`: `{"kind": "user_choice", "options": [2-5], "chosen": ...,
  "user_quote": ...}` or `{"kind": "user_spec", "user_quote": ...}`. The denial tells the
  assistant to ask the user and end its turn; the quote must come from the user's reply, typed
  in this session after the gate first blocked (3+ words, or the whole reply for a choice), as
  captured by the prompt hook; the original request, prompts recorded through
  `prepare`/`record`, subagent hand-backs and task notifications do not count. A `user_choice`
  quote must name the chosen option (its text, or its label such as `B` when the options are
  labelled `A) ...`). The first allowed write echoes the recorded decision and quote. The
  receipt lasts for the session; a subagent may keep its own (`agent_id`) or inherits the
  session's. Shell writes count only for operands of known writers (redirects, `sed -i`,
  `tee`, copy/move/link destinations, `dd of=`, `--write`/`--fix` formatters, files in a patch
  for `git apply`/`patch`, interpreter code that opens a file for writing); a screen file a
  command only reads does not trigger the gate.
- **At Stop** (after the verify gate), a turn that changed screen files without a design
  receipt is sent back with the design steps (only `BLOCKED:` waives it). Then it is sent back
  unless `project-context visual-proof PROJECT JSON` recorded `screenshots`
  (`[{"path": ..., "width": ...}]`, one width <= 430 and one >= 1024; existing PNG/JPEG/WebP
  files over 1 KB, newer than the last screen change, distinct) after that change, or the final
  message has a `NOT CHECKED VISUALLY: <reason>` or `BLOCKED:` line. Screen writes into another
  project this turn need that project's visual proof as well. Design and visual send-backs
  share one cap of 3 per turn.

### Spaces and walls

Why spaces are walled this way is in ADR 0008; the state-store lock and pinning are in ADR 0010;
company folders in the repos folder, per-repo personal notes and company-wide memory are ADR 0015.

- Layout: `<work root>/<Company>/` with a `.company` TOML marker (`id`, `name`) is a company
  space, and that company's repos sit inside it; it has shared `people/`, `notes/` and
  `notes/daily/`. Every folder outside a company is personal, including repos directly in the
  work root. The personal space has no folder (none is created or needed): each personal repo
  keeps its people files, notes and daily notes in its own git-ignored `.project-memory/`
  (`people/`, `notes/`, `notes/daily/`), read by that repo only. An old `Personal` folder stays
  walled from company sessions; doctor's `legacy_personal` check says when it still holds
  people or notes files (it moves nothing).
- Work root: `PROJECT_CONTEXT_WORK_ROOT`, else `work_root` in `~/.project-context/config.toml`,
  else `~/Work`. A repos folder works as the work root (for example
  `work_root = "~/Documents/GitHub"`): company folders and personal repos side by side. The work
  root itself is refused by the CLI and never enrolled.
- Commands: `project-context space new <id> [--name NAME]` creates `<work root>/<name or id>`
  and has the installer write its walls; only the user runs it (the command guard denies it to
  agents, like `forget --yes`); `space new personal` creates nothing. `project-context space
  list` shows the spaces (personal without a root folder). `project-context space refresh`
  regenerates every company's walls; `register` and `retire --yes` of a personal root run it
  too and report `walls` in their output.
- Walls: a company's generated Claude deny rules (its `.claude/settings.json` and cabinet) and
  Codex permission profile name every other space and every personal location: each direct
  child of the work root that is not a company folder (files and folders) and each registered
  personal repo outside the work root. A legacy `<work root>/Personal` is named only when it
  exists. Doctor's `wall_settings` check reports stale walls (a repo cloned or auto-enrolled
  after the last regeneration) and says when a company runs on Codex's workspace-write
  fallback, which cannot deny reads (there only the hook wall guard stops them).
- Company-wide memory: in a company space (the session's pin; for the CLI and MCP, their
  folder's space) per-prompt pointers, `search` and `fetch` also read the other registered
  repos inside the same company folder: read-only, current schema only, at most 10 (the most
  recently written), a busy store skipped after 50 ms with a notice. All siblings' items form
  one list weighted below local memory, so local results win ties, and at most 2 of the 5
  pointers come from siblings. Sibling pointers start with `[<repo name>]` and use
  `fetch:<project id>:<id>`, which `fetch` reads from that sibling only (ids a fetched sibling
  record cites are qualified too); any other project id is refused. Personal repos and other companies are never read. Writes stay per repo.
- Moving a repo into a company: `project-context space new <id> --name "<Company>"`, move the
  repo folder into the company folder, then `project-context register <new path>` from there.
  The store moves with the repo and keeps its project id, so the registry row and every chat
  binding follow the new root and no memory is lost. Start a new chat in the new folder (an
  open chat stays pinned to its old space). Personal people files and notes in the repo's
  `.project-memory/people` and `notes` must move out first: `register` refuses while they
  hold files and prints the exact command, `mkdir -p ~/_personal-notes-moved/<repo>-<time>
  && mv <repo>/.project-memory/people <repo>/.project-memory/notes
  ~/_personal-notes-moved/<repo>-<time>/` (outside the work root). Doctor's
  `company_personal_notes` check flags any company repo still holding them.
- Shared environment: the repository the main Claude folder links into (`~/.claude/rules`,
  `skills`, `hooks`, `CLAUDE.md` point at `<repo>/home/...`) is shared tooling, not a personal
  project. Company sessions may read and run its `home`, `scripts`, `packages`, `config`,
  `templates`, `docs`, `setup.sh`, `README.md` and `AGENTS.md` (never write them); its other
  entries (`.project-memory`, `reports`, `_to_delete` ...) stay walled like any personal
  location. An interpreter's script inside shared tooling (`python3 ~/.claude/skills/x/run.py`)
  counts as run, not written; its other arguments are still checked as possible writes.
- Store writes: the command guard denies a shell write to a project-context database (a
  `.project-memory` store, the registry, the state store). Read-only `sqlite3` stays allowed:
  SELECT-only SQL (with `-readonly`, any SQL except file-writing statements such as VACUUM
  INTO) and read-only dot commands (`.tables`, `.schema`, `.dump` ...; never `.backup`,
  `.output`, `.shell` and the like, `-readonly` or not). An interpreter naming a store in the
  same pipeline needs a `file:<store>?mode=ro` URI. The MCP `resolve_project` tool moves a
  chat's binding only when the named root is its own folder; the CLI's `resolve` never binds
  (use `project-context bind`).
- Cabinets: `~/.claude-spaces/<id>` and `~/.codex-spaces/<id>`, selected by the folder's direnv
  `.envrc` (`direnv allow` once per folder). A company session whose active client folder
  (`CLAUDE_CONFIG_DIR` / `CODEX_HOME`) is not that space's cabinet gets a notice at SessionStart
  and on the start card; it is not denied, but it then uses the shared client settings, memory
  and skills.
- Scope: retrieval, the start card and daily notes see only the session's pinned space.
- CLI and MCP: both pick their space from their folder (`CLAUDE_PROJECT_DIR`, else the cwd),
  so while walls exist the wall guard checks every folder a shell command may run the CLI in
  (after any `cd`, or a launcher's folder option such as `uv run --directory`, `env -C`,
  `fd --base-directory` or `tmux -c`; scratch folders do not count) against the pin, looking
  through zsh precommand modifiers (`noglob`, `nocorrect`, `builtin`, `command`, `exec`, `-`).
  An inherited `CLAUDE_PROJECT_DIR` outside the pin denies any CLI call, and with `CDPATH` set
  a bare relative `cd` is "can't tell". It denies `find -execdir/-okdir` running the CLI, a
  copy or link of the CLI, setting, exporting, unsetting or looping over `CLAUDE_PROJECT_DIR`
  or `PROJECT_CONTEXT_WORK_ROOT`, `set -a` / `allexport`, and any word that names the CLI
  (`project-context` as a token, `-m project_context`, `project_context.cli`) before the
  CLI's own invocation, whatever program gets it (`sqlite3 .shell`, `ed !`, `expect`, tmux,
  `perl`/`python`/`node` system calls), except text for `echo`/`printf` and plain readers
  (`cat`, `grep`, `rg`, `git commit -m`, `git log` ...). A second layer sits in the CLI
  itself: while walls exist, every command that opens a project store, resolves a space or
  starts the MCP server (every space-scoped and admin command, `register`, `restore`, `mcp`)
  refuses to run from a folder any session can reach outside its own space (`/`, the home
  folder and the folders above the work root, scratch roots, devices, system and toolchain
  paths, shared client tooling, its entries' real folders such as a linked skill's repository
  folder, and cabinets); personal folders such as an ordinary repository stay usable. No
  command is exempt; the LaunchAgent runs `doctor --any-space`, a flag only the user may pass.
  `hook` (the session pin decides), `selftest` (its own HOME), `space`, `rules-budget` and
  `changelog-check` open no project store. These layers stop accidents, not a deliberately
  evasive agent (ADR 0008 threat model). A project-context MCP tool is
  denied when its `project_id`, `explicit_ref`, `root` or `workspace_roots` lies outside the
  pinned space.
- Unknown input: a tool input that is not an object, and a namespaced tool name (`fs.read`,
  `srv__read`), are checked as unknown tools; a non-object input is denied.
- Sealed sessions: a damaged pin, a busy or unreadable pin store, or a walled folder seals the
  session. SessionStart, each prompt and Stop then say "space sealed" or "space pin
  unavailable: project context and Stop checks skipped": no memory is read or written and the
  verify gate does not run, because a sealed session owns no project.
- State store: while any wall exists, tools and shell commands may not write under
  `~/.project-context`; only the `project-context` program does. Creating
  `~/.project-context/context-off` or editing `config.toml` is therefore a user action.

### Continuity

Why the Stop record check blocks once is in ADR 0009.

- Resume note: `.project-memory/resume/<branch>.md` (git-ignored; last five versions kept).
  Headings: `Goal`, `Done`, `In flight`, `Next step`, `Exact commands`, `Open questions`.
  A session in a linked git worktree edits the copy inside its own worktree (seeded from the
  main checkout's note); the hook copies each save back to the main checkout's note, so the
  session never needs to write outside its worktree. The worktree copy is kept out of git
  through the repository's `info/exclude`, never a tracked file.
- Start card: at most 2,000 characters; its content depends on the start source.
- Stop record check: after source changes, update the resume note; when verification passed,
  also add a `- [area]` line to `CHANGELOG.md`. A missing record sends the turn back once.
- Daily note: `<company>/notes/daily/YYYY-MM-DD.md` (all of that company's repos), or a personal
  repo's own `.project-memory/notes/daily/YYYY-MM-DD.md` (that repo only), regenerated from the
  turn log.

### Context pointers

Each prompt gets at most five pointer lines (`kind · title · level · locator`), each shown once
per session and reset after clear or compaction. Short prompts (under 25 characters),
acknowledgements and slash commands get none, and nothing is injected below the score threshold.
An item must cover at least 0.3 of the prompt's distinct terms, and so must the best item. These
0.3 thresholds are provisional: they were set on synthetic probes, not labelled real prompts,
and `packages/project_context/tools/tune_context_gate.py` re-measures them. Sources are memory
records (in a company repo, also the memory of its sibling repos, labelled `[<repo name>]`),
repo docs split by heading, people files (`<company>/people/*.md`, or a personal repo's own
`.project-memory/people/*.md`
with a `Scope:` line), and the Understand Anything code graph when
`.ua/knowledge-graph.json` exists (built and refreshed by the session's AI in auto mode; see Code map auto mode). People files are indexed only
into projects of their own space and pass the same wall, file-safety (no symlinks, secrets or
oversize files) and score checks as other pointers; their locator is a `~/…` path (or
`<space folder>/people/…` outside HOME), never an absolute path. Pause injection with
`.project-memory/context-off`, `~/.project-context/context-off` or `PROJECT_CONTEXT_OFF=1`; the
start card then says lookups are paused.

Pointers reset after compaction through the `PostCompact` hook, added in Phase B. Codex treats it
as a new hook and asks for trust once; until it is trusted, Codex resets pointers only on a
SessionStart `startup`, `clear` or `compact`.

### Code map auto mode

Every code project (at least 5 source files) keeps an Understand Anything code map in auto mode,
in both clients. The start card (`code_graph.auto_mode`) adds one line when work is due: no map
yet → build it once with `/understand --auto-update`; a map with auto mode off → turn it on; a
folder without git → ask the user before `git init`, because updates are found through commits.
After a commit (`git commit`, `merge`, `cherry-pick`, `rebase`), the PostToolUse hook
(`code_graph.commit_nudge`) and a stale map at session start point to the updater,
`~/.understand-anything-plugin/hooks/auto-update-prompt.md`, in both clients. The one exception:
when the native Claude Code Understand Anything plugin is installed (its plugin cache holds
skills; `space_layout.native_claude_plugin`, the same check the installer uses), its own hooks
ask for the refresh in Claude Code, so the engine stays quiet there. The installer does not
install native plugins; see the README for the optional `claude plugin install` commands. Builds and refreshes use the
session's own AI and cost tokens; the hooks themselves only print instructions.

### Memory quality

Identical facts are stored once and near-identical facts merge their evidence. A newer fact
about the same subject closes the older one, which is kept as history. Levels are `proposed`,
`observed` (machine evidence written only by hooks) and `confirmed`. Large topics get a summary
record. Long prompts keep their head and tail. Chunks that still look like secrets after
redaction are quarantined and never indexed. `project-context forget UUID TARGET` previews what
would be deleted; with `--yes` it deletes a record (or a person) and its source evidence, and
logs only the id and time. It exits 2 when the deletion committed but the physical removal
(VACUUM, WAL truncation, projection) did not finish, so the text may still be on disk; close
other project-context sessions and run it again with `--yes` to retry only that step. Backups
are never modified; the output lists any that still hold the forgotten text. Forget also
rewrites the space's profile file (`~/.project-context/profiles/<space>.md`; a failed rewrite
leaves the run incomplete) and drops the forgotten ids, their `fetch:` locators and a forgotten
person's people-file locators (a `people/` file whose name or a whole heading is the person's
name) from delivered-context receipts. People files
(`<space>/people/*.md`) are sources, not store data: forgetting a person purges only the
derived rows in that project, and the file is indexed again on the next refresh. Edit or
delete the file itself to remove it for good.

**Tool events and injected context.** A tool call is stored as a short summary, never whole
file contents or full output: write tools (Edit, Write, MultiEdit, NotebookEdit, apply_patch)
keep only their changed paths; other tools keep the tool name, the paths they named, the shell
command, the exit status or error flag and the first 2,000 bytes of the result (redacted before
the cut). Tool events are never extracted into facts. Injected context (hook lookups, session
cards and Codex's `# AGENTS.md instructions` and environment blocks) is stored for provenance but
never extracted, never indexed for search and never shown as a pointer.
`project-context slim UUID` previews how much an older store would shrink; with `--yes` it takes
a snapshot under `.project-memory/backups/` first (and refuses if that fails), rewrites
oversized old tool bodies to the same summaries, drops injected context from the search index,
then runs VACUUM and truncates the WAL. Event ids, revisions, metadata and every fact's evidence
ids are kept. It refuses while another session is writing (close or idle the assistant
sessions and retry), and a second run finds nothing to do. The snapshot keeps the full old
bodies until you remove it.

**Links between facts (ADR 0011).** Each memory batch from `claim_extraction` offers up to 6
current facts as `link_candidates` (found by the lookup's own keyword ranking on the batch's most
frequent words) with a short `link_hint`. The active assistant may link a new fact to a batch
fact or a candidate (`depends_on`, `supports`, `contradicts`, `updates`, `related`; at most 6
per batch, each quoting its evidence). Invalid fact links are listed in the receipt's
`skipped_relations` and never block the facts. The submission schema is sent once per session
(later claims return `schema_ref`); it comes again after startup, clear or compaction, with
`full_schema=true`, and in any schema error. When fewer than 5 pointers qualify, the lookup may
add one linked, current, unseen fact as `related`; `PROJECT_CONTEXT_RELATED=0` turns that off.
Links appear in the memory map's `## Relationships` sections and so in the Understand Anything
picture.

`project-context rules-budget [--paths PATH ...] [--text]` measures the always-loaded rules
(default: the active Claude profile's `rules/` folder, its `CLAUDE.md` and every file that
`CLAUDE.md` imports with `@path`, each counted once). The total warns from 24 KiB (24,576
bytes) and fails from 32 KiB (32,768 bytes); `doctor --check rule_budget` reports the same.

### Health and self-maintenance

`project-context doctor [UUID] [--check NAME] [--no-network] [--repair]` runs the selected
checks (all by default; `--check` may repeat) with no time limit. It exits 1 when any check
that ran failed, and 0 otherwise; a check skipped by `--no-network` does not count as a
failure. With a project UUID it also prints the existing status, integrity and router fields,
and `--repair` rebuilds that project's records search index when `records_index` finds it out
of step (`--repair` needs a UUID). Store checks read the projects of the registry in use (the
global `--registry` option, else the default one under `HOME`), but only a run against the
default registry writes `~/.project-context/health.json`, so a scratch registry never changes
what the start card shows. A plain `doctor` (no `--check`) also refreshes the docs, code graph
and people indexes of every project in its folder's space (every space with `--any-space`, as the
LaunchAgent runs it) with no size cap, so a code graph the prompt path defers is indexed there; projects with refresh
warnings are listed under `index_refresh`. The prompt path names a deferred graph once per
session. `codex_hook_trust` reads the trust state from the `config.toml` beside the registered
Codex `hooks.json`.

The checks are `hooks_registered`, `codex_hook_trust`, `hook_commands_executable`,
`mcp_reachable`, `memory_map_freshness`, `code_graph_freshness`, `rule_budget`,
`quarantined_secrets`, `wall_settings`, `cabinets`, `extraction_backlog`, `records_index`,
`container_roots`, `checksums`, `launch_agent` and `daily_run_overdue`. `mcp_reachable` and `launch_agent` start
processes, so `--no-network` (and SessionStart) skips them. `daily_run_overdue` judges offline,
from saved state, whether the LaunchAgent's last full run is more than 48 hours old.
`records_index` compares each store's search index with its records. `container_roots` flags
a registered root that is a container (ADR 0014; registered projects below it count too) and
advises `project-context retire <id>`.

Results report counts, names and booleans only, never a configuration value, and store checks
count problems without naming another space's projects. File paths of the user's own items
appear only in a result's `paths` field, which `doctor` prints and `health.json` never stores.
The next start card lists up to five failures with their fix, and SessionStart reruns the
offline checks when the last such run is more than 24 hours old. Checks only read: none trusts
Codex hooks, re-enables the LaunchAgent or rebuilds a graph.

On macOS the installer adds a daily LaunchAgent, `com.project-context.health`, in
`~/Library/LaunchAgents/`; macOS shows a one-time "Background item added" notice. It runs `project-context doctor --any-space` (full, with network,
across every space: launchd starts it in `/`, which the CLI otherwise refuses while walls exist;
`health.json` keeps counts only) at 09:30 and at
load, writes its output to `~/.project-context/logs/health.out.log` and `health.err.log`, and is
loaded with `launchctl bootout` and then `bootstrap`. To stop it, turn it off in System Settings
> General > Login Items & Extensions: doctor reports that as a note, not a failure, and a later
`./setup.sh` respects the choice and never re-enables it. `--unlink` boots it out and deletes the
plist only if the plist still matches the journal; an edited plist is left in place with the
commands to remove it. The logs are kept.

The install journal (`~/.project-context-install.json`) holds a checksum manifest of every owned
item. `doctor --check checksums` and `./setup.sh --check` classify drift as `missing`,
`retargeted`, `replaced-by-file`, `dangling`, `source-changed`, `user-edited`, `owned-removed`
(the file holds none of the installer's entries) or `unreadable`. `source-changed` is
informational, because `home/` is the live source; every other class fails the check. An
install made before the manifest existed gets a note to re-run `./setup.sh`.
Owned links whose source is gone (a skill removed from this repository) are moved aside to
`~/.project-context-backups/<stamp>/` on the next install and listed by `--check` and
`--dry-run`; dangling links the installer does not own are never touched.

`project-context selftest` builds a throwaway HOME, work root, registry and client folders in a
fresh system temp folder (removed afterwards, also on failure or Ctrl-C), stubs `launchctl`,
points proxies at a closed port, and feeds every hook synthetic payloads for both clients. It
checks output shape, exit codes, time limits, the guard denials (a secret, `rm -rf src`, wall
crossings including Codex `apply_patch`) and that no hook fails open. It prints JSON with `ok`,
`passed`, `failed` and the per-case results.

`./setup.sh --rehearse` copies the owned paths into a temporary HOME, installs
there with `launchctl` stubbed, prints the diff (paths and line counts only), runs the self-test,
unlinks, and confirms that no installer-owned item remains. It then runs a read-only
`--check` against the real profile. Its "Not rehearsed" list names what the temporary HOME
cannot cover: company spaces (walls, `.envrc` and cabinets live in real project folders), a
symlinked skills folder (a real install refuses to add skills inside it; the rehearsal uses a
real folder) and the exact location of a custom `CLAUDE_CONFIG_DIR` or `CODEX_HOME`. "No
residue" means no installer-owned item remains: `*.pre-project-context` backups, the journal,
the LaunchAgent logs and runtime data under `.project-context/` are expected leftovers. Run it
from the checkout the profile was installed from: links into another checkout count as
collisions.
