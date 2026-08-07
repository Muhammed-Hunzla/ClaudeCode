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

## Web & browser tools — pick the right one
- **Drive/test your own app** (click/fill/assert, screenshot, multi-browser, CI tests)
  → **Playwright MCP** (visible browser; see `verification.md`).
- **Diagnose / measure** a page (why it's slow/broken: performance, Web Vitals,
  Lighthouse, console errors, network) → **Chrome DevTools MCP**. Pairs with Playwright:
  Playwright *acts*, DevTools *observes*.
- **Your REAL, logged-in Chrome** (auth-gated flows, admin dashboards, your sessions)
  → **Browser MCP** (extension-based). ⚠️ It operates your live browser with all your
  logins/2FA — enable it only for a task that genuinely needs your real session, and
  treat it like a credential (see `secrets.md`). Prefer Playwright for ordinary testing.
- **Quick single-page read or a web search** → built-in **WebFetch / WebSearch**.
- **External web content at scale** — crawl a whole docs site, structured JSON
  extraction, JS-heavy/anti-bot pages → **Firecrawl MCP** (`scrape`/`search` are
  keyless; `crawl`/`map`/`extract` need `FIRECRAWL_API_KEY` in the env, per `secrets.md`).

## Guardrail
Don't enable more than ~3–5 MCP servers at once — too many tool descriptions
degrade reasoning. Swap based on the current task.
