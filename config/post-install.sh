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
