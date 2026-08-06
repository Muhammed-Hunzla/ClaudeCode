#!/usr/bin/env bash
# SessionStart hook: keep .claude/ out of git in every project.
# .claude/ is the LOCAL AI workspace (config, skills, specs, AI-understanding docs)
# — never shared. This adds `.claude/` to the project's .gitignore if missing.
# Idempotent and non-destructive.
set -euo pipefail

[[ -d .git ]] || exit 0

# Already ignored (e.g. via a global gitignore)? Nothing to do.
if git check-ignore -q .claude 2>/dev/null; then exit 0; fi

gi=".gitignore"
touch "$gi"
if ! grep -qxE '\.claude/?' "$gi" 2>/dev/null; then
  {
    echo ""
    echo "# Local Claude Code workspace (AI config, skills, specs, docs) — not shared"
    echo ".claude/"
  } >> "$gi"
  echo "[gitignore] added .claude/ to $gi — local AI workspace kept out of the repo"
fi
