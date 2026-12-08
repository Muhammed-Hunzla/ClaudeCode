#!/usr/bin/env bash
# One portable governance adapter; event is supplied by the native lifecycle binding.
set -euo pipefail
hook_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
event="${1:-}"
case "$event" in
  SessionStart)
    bash "$hook_dir/gitignore-guard.sh"
    bash "$hook_dir/doc-check.sh"
    ;;
  PostToolUse) bash "$hook_dir/doc-staleness.sh" ;;
  *) exit 0 ;;
esac
