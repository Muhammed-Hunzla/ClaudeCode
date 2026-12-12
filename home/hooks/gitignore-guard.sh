#!/usr/bin/env bash
# SessionStart: ignore generated local artifacts and credentials, preserving team config.
set -euo pipefail
project_root="$(git rev-parse --show-toplevel 2>/dev/null)" || exit 0
cd "$project_root"
gi=".gitignore"; touch "$gi"
changed=0
ensure() { grep -qxF "$1" "$gi" 2>/dev/null || { echo "$1" >> "$gi"; changed=1; }; }
local_artifact() {
  # Intentionally shared/tracked configuration and documentation retain their policy.
  [[ -n "$(git ls-files -- "$1" 2>/dev/null)" ]] && return 0
  ensure "$1"
}
for path in .project-memory/ .ua/ .understand-anything/ \
  .claude/settings.local.json .claude/settings.local.json.pre-project-context \
  .claude/CLAUDE.md .claude/AGENTS.md .claude/CHANGELOG.md \
  .claude/docs/DECISIONS.md .claude/docs/ROADMAP.md .claude/docs/KNOWN_ISSUES.md; do
  local_artifact "$path"
done
# Never add a blanket .claude/ ignore. Preserve any existing user-selected one.
ensure ".env"
ensure ".env.*"
ensure "!.env.example"
ensure "*.pem"
ensure "*.key"
ensure "*.p12"
ensure "*.pfx"
ensure "secrets.json"
ensure "_to_delete/"
[[ "$changed" -eq 1 ]] && echo "[gitignore] guarded generated local artifacts and secret files in $gi"
exit 0
