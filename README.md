# Shared Claude Code and Codex environment

One repository that sets up the same working environment for two coding assistants,
Claude Code and Codex. Rules, skills and guards are written once here and linked into both
clients, so a change made in this repository is live in both as soon as it is saved.

## What it installs

- **Rules**: 11 short always-on rules (`home/rules/`), named by the router `home/CLAUDE.md`.
  Claude reads them through a `rules` link; Codex gets a managed block in its `AGENTS.md`
  that lists their absolute paths.
- **Skills**: 13 on-demand skills (`home/skills/`) that load by their own description,
  plus the upstream Superpowers, Understand Anything and UI/UX Pro Max skills.
- **Guards**: lifecycle hooks for both clients that block secrets, destructive commands and
  crossings between company spaces, require a reuse receipt before edits and a user-approved
  design plus phone and desktop screenshots for UI changes (ADR 0013), and run the
  project's checks before a session stops.
- **Project memory**: the `project-context` engine (`packages/project_context`) keeps each
  project's history, decisions and resume notes in that project's ignored `.project-memory/`
  folder and serves them to both clients through hooks and an MCP server. A company folder
  (a `.company` marker, for example `~/Documents/GitHub/<Company>/`) holds that company's
  repos, which also read each other's memory; personal repos keep their notes and people in
  their own `.project-memory/` (ADR 0015).
- **Company walls**: a chat inside a company folder cannot reach other companies or personal
  repos, but it can still read and run the shared toolkit: these rules and skills, the
  upstream skills (UI/UX Pro Max's design database included) and this repository's shared
  folders. Folder names with spaces work.
- **Resume notes**: each branch keeps a resume note under `.project-memory/resume/`. A chat in
  a linked git worktree writes its note inside the worktree (seeded from the main checkout's
  note) and copies it back to the main checkout when it saves.
- **Health check**: `project-context doctor`, run daily on macOS by a LaunchAgent; failures
  show on the next session's start card.
- **Code maps**: Understand Anything knowledge graphs, built and refreshed in auto mode.

## Prerequisites

| Tool | Why |
|---|---|
| [Claude Code](https://claude.com/claude-code) and [Codex](https://developers.openai.com/codex) | the two clients (install one and pass `--client`, or both) |
| git | cloning this repository and the upstream skills |
| Node.js >= 22 and pnpm >= 10 | building the Understand Anything core; npx-based MCP servers |
| Python 3 and [uv](https://docs.astral.sh/uv/) | the installer, and the `project-context` runtime (uv installs Python 3.13 for it) |

## Quick start

```bash
git clone https://github.com/Muhammed-Hunzla/ClaudeCode.git
cd ClaudeCode
./setup.sh --check      # read-only: prerequisites, collisions, drift
./setup.sh              # install the runtime and upstream skills, configure both clients
```

Then sign in to each client, and approve the Codex hooks once when Codex asks (the installer
never writes trust for you). Keep this checkout where it is: the clients link to it.

When company spaces exist, the installer adds Codex permission profiles and sets
`default_permissions = ":workspace"` in `~/.codex/config.toml` (Codex refuses to start with
profiles but no default). A `default_permissions` line you set yourself is kept.

### Optional: native Claude Code plugins

The installer clones Superpowers, Understand Anything and UI/UX Pro Max and links their skills
for both clients; it does not install Claude Code plugins. Without the native Understand
Anything plugin, the project-context hooks ask for the code-map refresh after commits in Claude
Code as they do in Codex. To use the native plugins instead (their agents and hooks too), run:

```bash
claude plugin marketplace add obra/superpowers-marketplace
claude plugin marketplace add Egonex-AI/Understand-Anything
claude plugin marketplace add nextlevelbuilder/ui-ux-pro-max-skill
claude plugin install superpowers@superpowers-marketplace
claude plugin install understand-anything@understand-anything
claude plugin install ui-ux-pro-max@ui-ux-pro-max-skill
```

Re-run `./setup.sh` afterwards: it then skips the skill links the native plugins already
provide. The installer also no longer pre-installs the Playwright browser; run
`npx playwright install chromium` once if you use the `playwright` MCP server.

## Commands

| Command | Does |
|---|---|
| `./setup.sh` | Install the runtime and capabilities and configure both clients |
| `./setup.sh --client claude-code` / `--client codex` | Configure one client only |
| `./setup.sh --check` | Read-only diagnostics, including drift and stale links |
| `./setup.sh --dry-run` | Print what would change, change nothing |
| `./setup.sh --mcp playwright` | Also register an MCP server (`playwright`, `firecrawl`, `chrome-devtools`, `browsermcp`; repeatable) |
| `./setup.sh --unlink` | Remove only what the installer owns; project memory stays |
| `./setup.sh --rehearse` | Practise an install in a temporary HOME, show the diff, run the self-test, unlink, confirm nothing is left |
| `project-context doctor` | Run the health checks; non-zero exit when one fails |
| `project-context selftest` | Drive every hook for both clients in a throwaway HOME |
| `project-context slim UUID` | Preview (and with `--yes`, user only) shrinking an older project store |
| `project-context retire UUID` | Preview (and with `--yes`, user only) unregistering a project; its store moves to `_to_delete/`, never deleted. Add `--any-space` for a project outside the current space; the preview prints the exact apply command |
| `project-context space new <id>` / `space list` / `space refresh` | Create or list company spaces (personal needs no folder); regenerate their walls |
| `project-context rules-budget` | Measure the always-loaded rule size |

`./setup.sh` passes every option to `scripts/install-environment.py`; run it with `--help`
for the full list.

## Folder layout

Generated from the tracked files:

```
.
├── AGENTS.md                      how an AI maintains this repository
├── README.md
├── setup.sh                       thin wrapper around scripts/install-environment.py
├── config/
│   ├── clients/                   per-client hook contracts; MCP servers and upstream skill sources (mcp.json)
│   └── environment-capabilities.json   hand-written capability entries (rules, skills, templates are derived)
├── docs/
│   ├── PROJECT_CONTEXT.md         operations guide for the engine and installer
│   └── decisions/                 ADRs 0001-0015
├── home/                          linked into the clients (the repository is the live source)
│   ├── CLAUDE.md                  router naming the rules
│   ├── settings.json              the author's own Claude settings (not linked by the installer)
│   ├── rules/                     11 always-on rules
│   ├── skills/                    13 on-demand skills
│   ├── agents/                    doc-keeper
│   ├── commands/                  /bootstrap
│   └── hooks/                     client-governance, gitignore-guard, doc-check, doc-staleness, governance-docs
├── packages/
│   └── project_context/           the engine: src/, tests/, tools/, pyproject.toml
├── scripts/
│   ├── install-environment.py     the installer
│   └── external-capabilities.py   locates the upstream skills
├── templates/                     per-project docs copied by /bootstrap
│   ├── README.md
│   └── claude/                    AGENTS.md, CHANGELOG.md, CLAUDE.md, docs/
└── tests/
    └── test_install_environment.py
```

## Changing what is installed

- **Rules, skills, agents, commands, hooks**: edit the files under `home/`. They are already
  live through the links; the capability manifest picks up new rules and skills by itself.
- **MCP servers and upstream skills**: `config/clients/mcp.json` (`servers`,
  `upstream_sources`), then re-run `./setup.sh` (with `--mcp NAME` for a server).
- A removed skill's link is moved aside on the next `./setup.sh`; `--check` lists it first.

## What never goes to Git

- `.project-memory/` (project history, indexes, resume notes) and `.ua/` (code maps).
- Secrets: `.env` files, `config/mcp.json` and any key file. Names go in `.env.example`.
- Locally bootstrapped governance docs in this repository: `CHANGELOG.md`, `docs/ROADMAP.md`,
  `docs/KNOWN_ISSUES.md`.
- Machine state: `.claude/settings.local.json`, `home/skills/synced/`, virtual environments
  and caches.

## Learn more

- [docs/PROJECT_CONTEXT.md](docs/PROJECT_CONTEXT.md): setup and enrollment, CLI and recovery,
  spaces and walls, health checks, rehearsal and verification.
- [docs/decisions/](docs/decisions/): why it is built this way, one ADR per decision.
- [AGENTS.md](AGENTS.md): how an AI changes and tests this repository.
