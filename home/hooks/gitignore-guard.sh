#!/usr/bin/env bash
# SessionStart hook: keep local + sensitive files out of git in every project.
# Ensures .gitignore excludes the local AI workspace (.claude/) and common secret
# files — BEFORE anything is written (gitignore can't un-track an already-committed
# file). Idempotent, non-destructive; keeps .env.example tracked.
set -euo pipefail

[[ -d .git ]] || exit 0
gi=".gitignore"; touch "$gi"
changed=0
ensure() { grep -qxF "$1" "$gi" 2>/dev/null || { echo "$1" >> "$gi"; changed=1; }; }

# .claude/ — local AI workspace (skip if already ignored, e.g. via a global gitignore)
if ! git check-ignore -q .claude 2>/dev/null && ! grep -qxE '\.claude/?' "$gi" 2>/dev/null; then
  printf '\n# Local Claude Code workspace (AI config, skills, specs, docs) — not shared\n' >> "$gi"
  echo ".claude/" >> "$gi"; changed=1
fi

# Secret files — never commit. Order matters: the !.env.example negation must follow
# .env.* so the placeholder template stays tracked.
grep -qxF ".env" "$gi" 2>/dev/null || printf '\n# Secrets — never commit\n' >> "$gi"
ensure ".env"
ensure ".env.*"
ensure "!.env.example"
ensure "*.pem"
ensure "*.key"
ensure "*.p12"
ensure "*.pfx"
ensure "secrets.json"

[[ "$changed" -eq 1 ]] && echo "[gitignore] guarded .claude/ + secret files in $gi"
exit 0
