# Environment Router

Pointers only; rule content lives in the rule files (symlinked from the ClaudeCode repo, so edits here edit the repo).

@rules/reusability.md

**Always-on rules** (`~/.claude/rules/`): `project-context.md`, `workflow.md`, `principles.md`, `reusability.md`, `verification.md`, `secrets.md`, `code-quality.md`, `git-workflow.md`, `spec-first.md`, `tooling.md`, `premium-design.md`.

**Self-routing:** skills (`~/.claude/skills/<name>/SKILL.md`), agents (`~/.claude/agents/<name>.md`) and commands (`~/.claude/commands/<name>.md`, invoke `/<name>`) load by their own `description` when relevant.

**Machinery, not context:** hooks (`~/.claude/hooks/*.sh`, wired in `settings.json`), MCP (`./setup.sh --mcp NAME`), plugins (`claude plugin ...`).
