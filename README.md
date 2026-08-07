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
│   └── post-install.sh         #   finishing steps (claude-mem worker, graphify CLI)
│
├── home/                       # MY authored config → SYMLINKED into ~/.claude/
│   ├── CLAUDE.md               #   thin ROUTER (indexes the rules)
│   ├── settings.json           #   theme + governance hooks
│   ├── rules/                  #   15 always-on rules — see the router for the index
│   ├── skills/                 #   explain-code · debug-helper · test-writer · graphify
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
./setup.sh              # install + symlink config into ~/.claude/
```

## Commands
| Command | Does |
|---|---|
| `./setup.sh` | Full install + link config |
| `./setup.sh --check` | Prerequisites only |
| `./setup.sh --dry-run` | Print actions, change nothing |
| `./setup.sh --unlink` | Remove the symlinks it created |

## Rules (15)
Always-on guidance, one per file, indexed by the thin `home/CLAUDE.md` router
(the router is the source of truth):

| Rule | Governs |
|---|---|
| `workflow` | **the one process (master map)** — phases + which rule/tool owns each |
| `code-quality` | single source of truth, naming, security baseline |
| `reusability` | build once / use everywhere; Rule of Three; wrong-abstraction guardrail |
| `git-workflow` | branching, commit format, PR conventions |
| `documentation` | the six-doc project standard (clean-root, `.claude/`) |
| `project-onboarding` | new vs existing project intake |
| `tooling` | prefer installed skills/plugins/MCPs over hand-rolling |
| `spec-first` | clarify → spec → approve → execute for substantial work |
| `verification` | "done" = verified: verify→fix loop, headless + browser testing, honest reporting |
| `repo-hygiene` | `.claude/` is local AI workspace, auto-gitignored; only README + code shared |
| `secrets` | creds/keys in gitignored `.env`; env-reference, never paste to chat |
| `superpowers` | when to engage the Superpowers pipeline (deliberate) |
| `claude-mem` | persistent memory as a recall aid; the memory hierarchy |
| `graphify` | build/refresh the codebase knowledge graph (aggressive) |
| `premium-design` | default to premium UI craft; use UI/UX Pro Max; match each project |

## Integrated skills
| Tool | What it does | Source | Rule |
|---|---|---|---|
| **Superpowers** | disciplined engineering pipeline (brainstorm→plan→TDD→review) | `obra/superpowers-marketplace` | `superpowers.md` |
| **claude-mem** | persistent cross-session memory (local worker + vector store) | `thedotmack/claude-mem` | `claude-mem.md` |
| **Graphify** | local codebase knowledge graph (`/graphify`, 36 langs) | `graphifyy` (uv tool) | `graphify.md` |
| **UI/UX Pro Max** | design-intelligence DB (styles, palettes, fonts, motion, UX) | `nextlevelbuilder/ui-ux-pro-max-skill` | `premium-design.md` |

## Changing what's installed
- **Plugins / marketplaces** → edit `config/plugins.txt` / `config/marketplaces.txt`
- **MCP servers** → `cp config/mcp.example.json config/mcp.json`, add keys, re-run
- **Post-install steps** (services, CLIs) → `config/post-install.sh`
- **Rules / skills / agents / commands / hooks** → edit files under `home/`
  (already live via symlink; just commit)

## Per-project docs (clean-root layout)
Inside any project, run `/bootstrap` to scaffold the governance docs from
`templates/` and populate them from the real code. The project root stays clean —
**only `README.md` at root; everything else under `.claude/`**, which Claude Code
auto-loads:

```
your-project/
├── README.md                    ← the only doc at root
└── .claude/
    ├── CLAUDE.md                 ← project router (auto-loaded, @imports AGENTS.md)
    ├── AGENTS.md                 ← agent build/test/conventions guide
    ├── CHANGELOG.md
    ├── docs/{DECISIONS,ROADMAP,KNOWN_ISSUES}.md
    └── skills/ agents/ commands/ settings.json   ← project-specific, if any
```

`/bootstrap` detects whether the project is **new** (author docs from a short chat)
or **existing** (reconstruct docs from the code + git history), and never
overwrites a file that already exists.

**`.claude/` is local, never pushed.** It's your AI workspace (config, skills, specs,
and all the docs above). The `gitignore-guard` hook auto-adds `.claude/` to each
project's `.gitignore`, so **only `README.md` + your project code get committed** —
the README is the single shared doc. (See the `repo-hygiene` rule.)

## License
Personal environment setup. Fork and customize.
