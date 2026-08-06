# Tooling Awareness

The installed marketplaces, plugins, skills, agents, and MCP servers exist to be
**used**, not showcased. Before writing something from scratch, check whether a
tool already does it.

## Order of preference
1. **Skill** — is there a skill whose description fits this task? Use it.
2. **Agent** — would a specialized subagent do this better? Delegate.
3. **MCP server** — is this an integration (CRM, scraping, payments, docs lookup)
   that a connected MCP already handles? Use the MCP, don't reimplement its API.
4. **Plugin command** — is there a `/command` for it?
5. **Roll your own** — only when nothing fits, and say *why* in one line.

## Discovery
- Skills/agents/commands are auto-surfaced by their descriptions — read them.
- MCP tools may be deferred; search for them before assuming they're absent.

## Guardrail
Don't enable more than ~3–5 MCP servers at once — too many tool descriptions
degrade reasoning. Swap based on the current task.
