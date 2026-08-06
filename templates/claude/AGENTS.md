# AGENTS.md

Instructions for AI coding agents working in this repository.
(Open standard — read by Claude Code, Copilot, Cursor, Codex, and others.)

## Project summary
<One paragraph: what this is, the stack, the entry points.>

## Setup
```bash
<how to install dependencies>
```

## Build / run / test
```bash
<build command>
<run command>
<test command>      # run this before considering any change done
<lint command>
```

## Conventions
- Language / framework: <>
- Formatting & lint: <tool + config location>
- Naming: <conventions the codebase follows>
- Directory layout: <where code, tests, config live>

## Guardrails
- <files or areas not to touch, e.g. generated code, migrations>
- Never commit secrets; key files are gitignored.
- Branch before committing; commit only when asked.

## Where things live
| Concern | Path |
|---|---|
| Source | <> |
| Tests | <> |
| Config | <> |
| Docs | `.claude/docs/` |
