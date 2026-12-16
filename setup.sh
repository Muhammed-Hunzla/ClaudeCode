#!/usr/bin/env bash
#
# Shared Claude Code + Codex environment setup: a thin wrapper around
# scripts/install-environment.py (run it with --help for every option).
#
# Usage:
#   ./setup.sh              # install runtime and capabilities, configure both clients
#   ./setup.sh --check      # read-only diagnostics (prerequisites, collisions, drift)
#   ./setup.sh --dry-run    # print actions, change nothing
#   ./setup.sh --unlink     # remove the links, hooks and entries this installer owns
#   ./setup.sh --rehearse   # practice install in a temp HOME, then remove it (not spaces or symlinked skills folders)
#   ./setup.sh --mcp playwright   # also register an MCP server (playwright, firecrawl, chrome-devtools, browsermcp)
#
set -euo pipefail

INSTALLER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/install-environment.py"

# A rehearsal reuses the installed runtime; it never installs the runtime or capabilities.
if [[ "${1:-}" == "--rehearse" ]]; then
  # No __pycache__ from the installer's helper modules in the repo.
  exec env PYTHONDONTWRITEBYTECODE=1 python3 "$INSTALLER" "$@"
fi

exec python3 "$INSTALLER" --install-runtime --install-capabilities "$@"
