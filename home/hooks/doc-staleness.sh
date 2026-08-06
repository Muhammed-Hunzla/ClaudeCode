#!/usr/bin/env bash
# PostToolUse hook: nudge to keep the LOCAL .claude/ docs current when code changes.
# .claude/ is gitignored (local AI workspace), so git won't show doc changes —
# compare file mtimes instead. Portable across macOS (BSD) and Linux (GNU).
set -uo pipefail

[[ -d .git ]] || exit 0
mtime() { stat -f %m "$1" 2>/dev/null || stat -c %Y "$1" 2>/dev/null; }

# Newest local project-doc mtime (skip if no docs yet — doc-check handles that).
docmax=0
for f in .claude/CHANGELOG.md .claude/docs/ROADMAP.md .claude/docs/KNOWN_ISSUES.md .claude/docs/DECISIONS.md; do
  [[ -f "$f" ]] || continue
  m=$(mtime "$f"); [[ "${m:-0}" -gt "$docmax" ]] && docmax=$m
done
[[ "$docmax" -eq 0 ]] && exit 0

# Any source file newer than the newest doc?
newer=$(find . -type f \
  \( -name '*.js' -o -name '*.ts' -o -name '*.tsx' -o -name '*.py' -o -name '*.go' \
     -o -name '*.rs' -o -name '*.java' -o -name '*.rb' -o -name '*.php' \
     -o -name '*.c' -o -name '*.cpp' -o -name '*.sh' \) \
  -not -path './.claude/*' -not -path './node_modules/*' -not -path './.git/*' 2>/dev/null \
  | while read -r f; do
      m=$(mtime "$f"); if [[ "${m:-0}" -gt "$docmax" ]]; then echo x; break; fi
    done)

[[ -n "$newer" ]] && echo "[DOCS] Code is newer than your local .claude/ docs — update ROADMAP/CHANGELOG/KNOWN_ISSUES."
exit 0
