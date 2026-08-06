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
