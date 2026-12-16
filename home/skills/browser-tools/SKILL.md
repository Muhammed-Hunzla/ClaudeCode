---
name: browser-tools
description: Pick the right web or browser tool — Playwright MCP to drive and test your own app, Chrome DevTools MCP to diagnose performance, Web Vitals, Lighthouse, console or network, Browser MCP for the user's real logged-in Chrome, WebFetch/WebSearch or Firecrawl MCP to read, search, crawl or extract pages — and how many MCP servers to keep enabled. Use before any browser automation, UI check, page diagnosis, web fetch, scrape or crawl.
---

# Browser and web tools

The general order (skill → agent → MCP server → plugin command → roll your own) lives in
`tooling.md`. For web and browser work:

- **Drive or test your own app** (click, fill, assert, screenshot, CI) → **Playwright MCP**.
- **Diagnose a page** (performance, Web Vitals, Lighthouse, console, network) → **Chrome DevTools
  MCP**. Playwright acts, DevTools observes.
- **The user's real logged-in Chrome** → **Browser MCP**, only when the task needs their session;
  treat it like a credential.
- **One page or a quick search** → WebFetch / WebSearch. Crawls, structured extraction,
  JS-heavy or anti-bot pages → **Firecrawl MCP** (`crawl`/`map`/`extract` need
  `FIRECRAWL_API_KEY` in the env; check the name only, per `secrets.md`).
- Keep about 3–5 MCP servers enabled; too many tool descriptions degrade reasoning. Swap per task.
