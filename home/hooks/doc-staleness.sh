#!/usr/bin/env bash
# PostToolUse hook (Write|Edit|MultiEdit): if code has been modified in this repo
# but no governance doc has been touched, nudge to update the docs.
# Clean-root layout: docs live under .claude/. Heuristic and non-blocking.
set -euo pipefail

[[ -d .git ]] || exit 0

changed=$(git status --porcelain 2>/dev/null | grep -cE '\.(js|ts|tsx|py|go|rs|java|rb|php|c|cpp|sh)$' || true)
docs_changed=$(git status --porcelain 2>/dev/null | grep -cE '\.claude/(CHANGELOG\.md|docs/(ROADMAP|KNOWN_ISSUES)\.md)' || true)

if (( changed > 0 && docs_changed == 0 )); then
  echo "[DOCS] Code changed but no .claude/ CHANGELOG/ROADMAP/KNOWN_ISSUES update yet — keep the docs living."
fi
