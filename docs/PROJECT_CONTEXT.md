# Project context operations

The design decision is [ADR 0001](decisions/0001-project-owned-context.md).
`packages/project_context` owns storage, identity, ingestion, structured knowledge,
retrieval, routing, connectors and optional processing. `scripts/install-environment.py`
installs owned integration entries for both supported clients without replacing
unrelated user settings. `config/environment-capabilities.json` inventories shared
rules and client adaptations.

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
project-context doctor UUID
project-context search UUID 'header decision'
project-context fetch UUID 'evidence-id-1,evidence-id-2'
project-context publish UUID
project-context graph UUID
project-context backup UUID
project-context restore /path/to/snapshot /new/project/.project-memory
```

Restore refuses to overwrite a directory. Project identity cannot be silently copied
to a second live root. After a deliberate move, register the new path. Worktrees
share the main checkout store. Branch metadata is retained when supplied by sources.
Backups are local; they do not protect against loss of the entire disk.

The router indexes bounded recent evidence and structured records. Older evidence
remains in SQLite and available through fallback search. Topic routing currently
uses explicit vocabulary, not a semantic model; unfamiliar wording can require an
expanded query. Publication uses a project lock and atomic index replacement,
retaining the prior generation and any generation used by the current graph.
The main router stays bounded by linking to record/entity catalogs. Graph refresh runs at completed-turn Stop hooks and can be requested explicitly; graph provenance states
its source revision and upstream fingerprints. Failed map jobs remain pending for the next completed turn or explicit refresh.
No dashboard opens automatically. Map staleness never blocks capture.

## Sources and processing

`project-context import-export UUID /selected/export.json --source selected-scope`
accepts normalized message objects (`id`, `text`/`body`, optional source status).
Selection is explicit. Live Slack/Teams/Granola accounts are not connected by setup.
`connectors.SourceAdapter` and `sync_source` are the common extension boundary;
platform-specific unattended sync is not claimed until a real account is tested.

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

The optional standalone provider API remains separate and disabled. Its
`processing.configure_processing` and `process_pending` require explicit provider
selection and budgets; there is no configured standalone provider implementation.

Historical text and common secret patterns are redacted before storage. Pattern
redaction is not a guarantee that arbitrary secrets are detectable: never deliberately
submit credentials. Memory, archives and generated maps stay out of Git.

## Verification

```sh
uv run --project packages/project_context --extra mcp pytest packages/project_context/tests -q
uv run --project packages/project_context --extra mcp ruff check packages/project_context
uv run --project packages/project_context --extra mcp mypy packages/project_context/src
uv build --project packages/project_context
python3 -m unittest discover -s tests -v
bash -n setup.sh home/hooks/*.sh
```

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

The receipt is stored inside the project's ignored database, scoped to the native
client, session, and prompt turn/revision. A different session or new user prompt
cannot reuse it. Read-only inspection and the receipt command stay available.
This replaces the rejected transcript-text prototype: intermediate narration is
not a reliable cross-client receipt. No model reasoning is read or stored.

The guard validates a recorded map, not its semantic quality or the truth of an
inspection claim. It is not an exhaustive shell parser and cannot recognize every
external mutation tool. Source/consumer review, style-isolation tests and honest
completion reporting remain mandatory. Native hook trust is never bypassed.
