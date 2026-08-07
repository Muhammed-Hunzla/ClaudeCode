#!/usr/bin/env bash
# Post-install finishing steps, run by setup.sh after plugins/MCP are configured.
# Keep each step guarded and non-fatal so a fresh install never hard-fails here.
set -uo pipefail

# --- claude-mem: initialize worker service + start it ------------------------
# The plugin install alone doesn't set up the local worker; these do.
if grep -qi 'claude-mem' "$(dirname "$0")/plugins.txt" 2>/dev/null; then
  echo "[post-install] claude-mem: initializing worker service"
  npx --yes claude-mem install 2>&1 | tail -3 || echo "[post-install] claude-mem install had issues (non-fatal)"
  npx --yes claude-mem start   2>&1 | tail -1 || echo "[post-install] claude-mem start had issues (non-fatal)"
  echo "[post-install] claude-mem worker UI: http://127.0.0.1:37701"
fi

# --- graphify: local codebase knowledge-graph CLI ----------------------------
# The /graphify skill + router entry already live in home/ (committed & symlinked),
# so a fresh machine only needs the CLI engine that the skill calls.
if command -v uv >/dev/null 2>&1; then
  echo "[post-install] graphify: installing CLI (graphifyy)"
  uv tool install graphifyy 2>&1 | tail -2 || echo "[post-install] graphify install had issues (non-fatal)"
else
  echo "[post-install] graphify: uv not found — skipping CLI install"
fi

# --- Playwright MCP: browser verification for the verification.md rule --------
if command -v claude >/dev/null 2>&1; then
  if ! claude mcp list 2>/dev/null | grep -qi '^playwright'; then
    echo "[post-install] registering Playwright MCP (user scope)"
    claude mcp add --scope user playwright -- npx -y @playwright/mcp@latest 2>&1 | tail -1 || echo "[post-install] playwright MCP add failed (non-fatal)"
  fi
  echo "[post-install] installing Playwright browser (chromium)"
  npx --yes playwright install chromium 2>&1 | tail -2 || echo "[post-install] browser install had issues (non-fatal)"

  # Firecrawl MCP — keyless (scrape + search work with no key; crawl/extract need
  # FIRECRAWL_API_KEY in the environment, per secrets.md).
  if ! claude mcp list 2>/dev/null | grep -qi '^firecrawl'; then
    echo "[post-install] registering Firecrawl MCP (keyless)"
    claude mcp add --scope user firecrawl -- npx -y firecrawl-mcp 2>&1 | tail -1 || echo "[post-install] firecrawl MCP add failed (non-fatal)"
  fi

  # Chrome DevTools MCP — diagnose/measure (perf, Web Vitals, Lighthouse, console/network).
  if ! claude mcp list 2>/dev/null | grep -qi '^chrome-devtools'; then
    echo "[post-install] registering Chrome DevTools MCP"
    claude mcp add --scope user chrome-devtools -- npx -y chrome-devtools-mcp@latest 2>&1 | tail -1 || echo "[post-install] chrome-devtools MCP add failed (non-fatal)"
  fi

  # Browser MCP — drives your REAL logged-in Chrome. Server registered here, but it
  # only works after you install + connect its Chrome extension (manual, one-time).
  if ! claude mcp list 2>/dev/null | grep -qi '^browsermcp'; then
    echo "[post-install] registering Browser MCP (needs its Chrome extension — see README)"
    claude mcp add --scope user browsermcp -- npx -y @browsermcp/mcp@latest 2>&1 | tail -1 || echo "[post-install] browsermcp MCP add failed (non-fatal)"
  fi
fi
