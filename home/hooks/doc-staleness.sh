#!/usr/bin/env bash
# PostToolUse advisory; existing project docs and generated local state stay separate.
set -uo pipefail
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/governance-docs.sh"
project_root="$(git rev-parse --show-toplevel 2>/dev/null)" || exit 0
cd "$project_root"
docmax=0
for name in "${GOVERNANCE_DOCS[@]}"; do
  if path=$(governance_doc_path "$name"); then
    m=$(governance_doc_mtime "$path")
    [[ "${m:-0}" -gt "$docmax" ]] && docmax=$m
  fi
done
[[ "$docmax" -eq 0 ]] && exit 0
newer=$(find . \
  -type d \( -name .git -o -name node_modules -o -name .venv -o -name venv \
    -o -name .project-memory -o -name .ua -o -name .understand-anything -o -name .claude \) -prune -o \
  -type f \( -name '*.js' -o -name '*.ts' -o -name '*.tsx' -o -name '*.py' -o -name '*.go' \
    -o -name '*.rs' -o -name '*.java' -o -name '*.rb' -o -name '*.php' \
    -o -name '*.c' -o -name '*.cpp' -o -name '*.sh' \) -print 2>/dev/null \
  | while IFS= read -r file; do
      m=$(governance_file_mtime "$file")
      if [[ "${m:-0}" -gt "$docmax" ]]; then echo x; break; fi
    done)
[[ -n "$newer" ]] && echo "[DOCS] Code is newer than project governance docs; review the existing ROADMAP/CHANGELOG/KNOWN_ISSUES as appropriate."
exit 0
