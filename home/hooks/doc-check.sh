#!/usr/bin/env bash
# SessionStart reminder; preserve the project's established documentation layout.
set -euo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/governance-docs.sh"
is_project=false
if project_root="$(git rev-parse --show-toplevel 2>/dev/null)"; then
  cd "$project_root"
  is_project=true
fi
for manifest in package.json pyproject.toml requirements.txt Cargo.toml go.mod pom.xml build.gradle; do
  [[ -f "$manifest" ]] && is_project=true
done
$is_project || exit 0
missing=()
[[ -f README.md ]] || missing+=("README.md")
[[ -f AGENTS.md || -f .claude/AGENTS.md ]] || missing+=("AGENTS.md")
for name in "${GOVERNANCE_DOCS[@]}"; do
  governance_doc_path "$name" >/dev/null || missing+=("$name.md")
done
if (( ${#missing[@]} > 0 )); then
  echo "[DOCS] Missing governance documentation: ${missing[*]}"
  echo "[DOCS] Use the bootstrap skill/workflow to create only missing documents; preserve existing authoritative layout."
fi
