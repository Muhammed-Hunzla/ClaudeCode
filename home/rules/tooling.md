# Tooling Awareness

Use installed tools before writing from scratch. Order: **skill → agent → MCP server → plugin command → roll your own** (say why in one line). Skills and agents surface by description; MCP tools may be deferred — search before assuming they're absent.

Web and browser:
- Drive/test your own app (click, fill, assert, screenshot, CI) → **Playwright MCP**.
- Diagnose a page (performance, Web Vitals, Lighthouse, console, network) → **Chrome DevTools MCP**; Playwright acts, DevTools observes.
- Your real logged-in Chrome → **Browser MCP**, only when the task needs your session; treat it like a credential.
- One page or a quick search → WebFetch / WebSearch. Crawls, structured extraction, JS-heavy or anti-bot pages → **Firecrawl MCP** (`crawl`/`map`/`extract` need `FIRECRAWL_API_KEY` in the env).

Keep about 3–5 MCP servers enabled; too many tool descriptions degrade reasoning. Swap per task.
