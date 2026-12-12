# Claude Code Environment Setup

One command to reproduce a complete Claude Code environment on any machine —
CLI, plugins, MCP servers, and a fully **routed** config where every concern
(rules, skills, agents, commands, hooks) lives in its own file, not a monolith.

## Design: routing, not one big file

Three buckets, no overlap:

```
ClaudeCode/
├── setup.sh                    # orchestrator — LOGIC only (symlink install, macOS-safe)
│
├── config/                     # WHAT external tools to install
│   ├── marketplaces.txt        #   plugin marketplaces (one per line)
│   ├── plugins.txt             #   plugins (one per line)
│   ├── mcp.example.json        #   template → copy to mcp.json (gitignored — keys)
│   └── post-install.sh         #   finishing steps (claude-mem worker, browser tools)
│
├── home/                       # MY authored config → SYMLINKED into ~/.claude/
│   ├── CLAUDE.md               #   thin ROUTER (indexes the rules)
│   ├── settings.json           #   theme + governance hooks
│   ├── rules/                  #   17 always-on rules — see the router for the index
│   ├── skills/                 #   explain-code · debug-helper · test-writer
│   ├── agents/                 #   doc-keeper
│   ├── commands/               #   /bootstrap
│   └── hooks/                  #   gitignore-guard · doc-check · doc-staleness
│
└── templates/                  # per-PROJECT docs, COPIED by /bootstrap
    ├── README.md               #   → project root (the only doc at root)
    └── claude/                 #   → project .claude/
        ├── CLAUDE.md  AGENTS.md  CHANGELOG.md
        └── docs/{DECISIONS,ROADMAP,KNOWN_ISSUES}.md
```

**Why symlink `home/`?** The repo becomes the *live* config: editing
`~/.claude/rules/code-quality.md` edits the repo file directly. Commit and it's
synced across machines. No drift, no separate sync script.

**Three routing layers:**
1. `home/CLAUDE.md` manually indexes the always-on **rules**.
2. **Skills / agents / commands** self-route — Claude Code loads each by its own
   `description`, only when relevant.
3. `setup.sh` routes each `config/` entry to its installer.

## Prerequisites
| Tool | Required | Why |
|---|---|---|
| Node.js + npm | yes | Claude Code CLI, npm MCP servers |
| git | yes | cloning marketplaces |
| Python 3 + [uv](https://docs.astral.sh/uv/) | recommended | python MCP servers |
| [GitHub CLI](https://cli.github.com/) | recommended | GitHub MCP |
| Anthropic account | yes | Claude Code subscription login or API key |

## Quick start
```bash
git clone https://github.com/Muhammed-Hunzla/ClaudeCode.git
cd ClaudeCode
chmod +x setup.sh
./setup.sh --check      # verify prerequisites
./setup.sh --dry-run    # preview every action
./setup.sh              # install: link shared config into Claude Code and Codex, register hooks, MCP and the health agent
```

## Commands
| Command | Does |
|---|---|
| `./setup.sh` | Install local runtime and configure both clients |
| `./setup.sh --check` | Read-only selected-client/runtime/collision diagnostics |
| `./setup.sh --dry-run` | Print actions, change nothing |
| `./setup.sh --unlink` | Remove owned shared-environment bindings; preserve archives |
| `./setup.sh --rehearse` | Practice install in a temporary HOME: show the diff, run the self-test, unlink, confirm no residue |
| `project-context doctor [--check NAME] [--no-network]` | Run the health checks; exits non-zero when one fails |
| `project-context selftest` | Drive every hook for both clients in a throwaway HOME |
| `project-context space new <id>` / `space list` | Create or list company spaces |

## Rules (17)
Always-on guidance, one per file, indexed by the thin `home/CLAUDE.md` router
(the router is the source of truth):

| Rule | Governs |
|---|---|
| `project-context` | every prompt: resolve the project, consult the router, capture outcomes |
| `workflow` | **the one process (master map)** — phases + which rule/tool owns each |
| `principles` | small working principles, context budget, report format |
| `code-quality` | single source of truth, naming, security baseline |
| `reusability` | build once / use everywhere; share from the second matching use; pre-build and completion checks |
| `git-workflow` | branching, commit format, PR conventions |
| `documentation` | shared governance docs; preserve existing layouts |
| `project-onboarding` | new vs existing project intake |
| `tooling` | prefer installed skills/plugins/MCPs over hand-rolling |
| `spec-first` | clarify → spec → confidence gate → execute for substantial work |
| `verification` | "done" = verified: verify→fix loop, headless + browser testing, honest reporting |
| `repo-hygiene` | precise local-state ignores; preserve intentionally shared team configuration |
| `secrets` | creds/keys in gitignored `.env`; env-reference, never paste to chat |
| `superpowers` | when to engage the Superpowers pipeline (deliberate) |
| `claude-mem` | persistent memory as a recall aid; the memory hierarchy |
| `understand-anything` | build/refresh the codebase knowledge graph (aggressive) |
| `premium-design` | default to premium UI craft; use UI/UX Pro Max; match each project |

## Integrated skills
| Tool | What it does | Source | Rule |
|---|---|---|---|
| **Superpowers** | disciplined engineering pipeline (brainstorm→plan→TDD→review) | `obra/superpowers-marketplace` | `superpowers.md` |
| **claude-mem** | persistent cross-session memory (local worker + vector store) | `thedotmack/claude-mem` | `claude-mem.md` |
| **Understand Anything** | codebase knowledge graph, chat, explanations, and dashboard (`/understand`) | `Egonex-AI/Understand-Anything` (plugin) | `understand-anything.md` |
| **UI/UX Pro Max** | design-intelligence DB (styles, palettes, fonts, motion, UX) | `nextlevelbuilder/ui-ux-pro-max-skill` | `premium-design.md` |

## Understand Anything

Installed by `setup.sh` through the marketplace/plugin lists. Requires Node.js >= 22
and pnpm >= 10 for the analysis tooling; the upstream skill builds its core on first use.
Code maps run in auto mode in every code project (the session card asks to build or
refresh them; see `docs/PROJECT_CONTEXT.md`). Use `/understand` to build or refresh, `/understand-chat`
to ask questions, `/understand-explain` for a focused explanation, and
`/understand-dashboard` to explore visually. Analysis uses the host's configured
AI model; it is not a zero-token local-only operation.

Generated `.ua/` data (or legacy `.understand-anything/`) stays local and ignored.
The authoritative usage policy is `home/rules/understand-anything.md`.

For Codex on another machine, use the upstream installer separately:

```bash
git clone https://github.com/Egonex-AI/Understand-Anything.git ~/.understand-anything/repo
bash ~/.understand-anything/repo/install.sh codex
```

Codex invokes these skills with `$understand`, `$understand-chat`, and
`$understand-explain`. Restart the client if new skills are not visible.

## Changing what's installed
- **Plugins / marketplaces** → edit `config/plugins.txt` / `config/marketplaces.txt`
- **MCP servers** → `cp config/mcp.example.json config/mcp.json`, add keys, re-run
- **Post-install steps** (services, CLIs) → `config/post-install.sh`
- **Rules / skills / agents / commands / hooks** → edit files under `home/`
  (already live via symlink; just commit)

## Shared per-project documentation
Use the bootstrap skill (`/bootstrap` in Claude Code) to create missing governance
documents and populate them from real code. New projects default to root `AGENTS.md`
and `docs/`, shared by Claude Code and Codex:

```
your-project/
├── README.md
├── AGENTS.md
├── CHANGELOG.md
├── docs/{DECISIONS,ROADMAP,KNOWN_ISSUES}.md
└── .claude/CLAUDE.md   # optional thin pointer to the shared files
```

Existing projects keep their established authoritative locations. Bootstrap never
overwrites or duplicates existing documents. See `home/rules/documentation.md` and
`home/commands/bootstrap.md` for the canonical policy and template mapping.

Generated archives, caches, and machine-local settings stay ignored. The
SessionStart guard uses precise local-artifact entries and preserves existing
user ignore choices. `.claude/` can contain intentionally shared team rules or
configuration; it is never newly blanket-ignored automatically. Existing
repository documentation stays authoritative and bootstrap never overwrites it.

## License
Personal environment setup. Fork and customize.

## Shared Claude Code and Codex environment

`./setup.sh` now prepares both clients by default. Use `--client claude-code` or
`--client codex` to select one, `--check` for diagnostics, `--dry-run` for a
side-effect-free preview, and `--unlink` to remove only owned bindings. The
installer installs the local project-context package with uv and Python 3.13
before activating hooks; its stable checkout must remain available. The runtime
command defaults to `~/.local/bin/project-context`. Test profiles can use
`--profile-root /absolute/temp/profile --runtime-command /absolute/test/binary`.

Shared policy remains in `home/rules/`. Codex receives a managed instruction
section with canonical absolute paths and discoverable skill links. Existing
personal instructions, unrelated hooks/settings, and project archives are
preserved. Unrelated or unreviewed existing skill directories remain collision blockers.
The three reviewed authored Codex skills may migrate only when their content
hash matches the reviewed version or canonical source; their full directories
receive timestamp backups and uninstall restores them. Existing
configuration receives a `.pre-project-context` backup before its first change.
Claude bootstrap now links the repository templates; Codex bootstrap and
read-only doc-keeper workflows reference the same canonical instructions.

Lifecycle bindings cover SessionStart, UserPromptSubmit, PreToolUse, PostToolUse, Stop and
PostCompact. Hook command strings never change between versions, so existing Codex trust stays
valid.
Codex hook configuration still requires the supported client's review/trust
flow. The installer never writes trusted hashes or bypasses hook approval.
Generated configuration alone is not proof of automatic prompt coverage.

`config/environment-capabilities.json` records each authored rule, skill,
command, agent, hook, external capability, and template with per-client bindings
and known limitations. Capability bindings include a portable UI/UX Pro Max wrapper over its original
search engine, native/fallback upstream skill discovery for Superpowers and
Understand Anything, and shared worktree-aware governance hooks. Default setup
can install missing upstream source capabilities and build the Understand
Anything core; existing native plugin installations are preserved. Runtime
behavior and native trust still require acceptance before claiming full parity.
Claude-Mem remains installed with preserved data, and is disabled locally only
for enrolled projects to avoid overlapping capture/cloud processing. Keep only selected MCP servers
enabled; configuration does not automatically activate every discovered server.

Legacy Claude CLI/marketplace/plugin/MCP/service installation remains available
explicitly as `./setup.sh --external-tools` (with legacy `--check`, `--dry-run`,
or `--unlink` after that switch). It can download tools and start services;
review the preview first. This stage is separate from shared configuration and
must not be used to claim verified Codex parity.

The shared project-context MCP stdio server is registered for both clients;
its installation includes the `mcp` optional dependency. Select additional
browser/research tools with repeated `--mcp playwright`, `--mcp firecrawl`,
`--mcp chrome-devtools`, or `--mcp browsermcp` options. Existing registrations
are preserved and are never silently replaced. No extra browser server is
enabled by default. BrowserMCP still requires its Chrome extension connection.

Enrolled projects use a precise machine-local Claude settings override to stop
overlapping Claude-Mem hooks, preserving all unrelated settings and the existing
plugin database. The local override may require restarting an already running
Claude session; it does not disable the plugin in other projects.

### Project context operations

See [the operations guide](docs/PROJECT_CONTEXT.md) for local history import,
retrieval, the separate context graph, backup/restore and verification commands.
The storage and client boundary is recorded in [ADR 0001](docs/decisions/0001-project-owned-context.md).

### Spaces, continuity and health

Company work lives in `~/Work/<Company>/` with a `.company` marker and is walled off from other
companies and from `~/Work/Personal` ([ADR 0008](docs/decisions/0008-company-spaces-and-walls.md)).
Each project keeps a per-branch resume note that the session-start card shows and the Stop hook
asks you to update ([ADR 0009](docs/decisions/0009-resume-notes-and-stop-record-check.md)). A daily
LaunchAgent runs `project-context doctor`; failures appear on the next start card. Details are in
[the operations guide](docs/PROJECT_CONTEXT.md).
