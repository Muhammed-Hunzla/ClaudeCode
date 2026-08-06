# Claude Code Environment Setup

One command to reproduce a complete Claude Code environment on any machine —
CLI, plugins, MCP servers, and a fully **routed** config where every concern
(rules, skills, agents, commands, hooks) lives in its own file, not a monolith.

## Design: routing, not one big file

Three buckets, no overlap:

```
ClaudeCode/
├── setup.sh                    # orchestrator — LOGIC only
│
├── config/                     # WHAT external tools to install
│   ├── marketplaces.txt        #   one marketplace per line
│   ├── plugins.txt             #   one plugin per line
│   └── mcp.json                #   MCP servers  (gitignored — holds keys)
│
├── home/                       # MY authored config → SYMLINKED into ~/.claude/
│   ├── CLAUDE.md               #   thin ROUTER (indexes rules; points elsewhere)
│   ├── settings.json           #   theme + hooks wiring
│   ├── rules/                  #   one always-on rule per file
│   │   ├── code-quality.md
│   │   ├── git-workflow.md
│   │   ├── documentation.md
│   │   └── tooling.md
│   ├── skills/<name>/SKILL.md  #   self-routing (by description)
│   ├── agents/<name>.md        #   self-routing (by description)
│   ├── commands/<name>.md      #   invoke with /<name>
│   └── hooks/*.sh              #   wired in settings.json
│
└── templates/                  # per-PROJECT docs, COPIED by /bootstrap
    ├── README.md  AGENTS.md  CHANGELOG.md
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
| Anthropic API key | yes | required to run Claude Code |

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

## Changing what's installed
- **Plugins / marketplaces** → edit `config/plugins.txt` / `config/marketplaces.txt`
- **MCP servers** → `cp config/mcp.example.json config/mcp.json`, add keys, re-run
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

## License
Personal environment setup. Fork and customize.
