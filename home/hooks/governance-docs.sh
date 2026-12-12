#!/usr/bin/env bash
# Shared governance-document locations for doc-check.sh and doc-staleness.sh.
# Sourced, not run as a hook. Existing authoritative layouts are honoured (ADR 0005):
# root, docs/, legacy .claude/ and an ADR directory (docs/decisions/) all count.

GOVERNANCE_DOCS=(CHANGELOG DECISIONS ROADMAP KNOWN_ISSUES)

governance_doc_candidates() {
  case "$1" in
    CHANGELOG) echo "CHANGELOG.md .claude/CHANGELOG.md" ;;
    DECISIONS) echo "docs/DECISIONS.md DECISIONS.md .claude/docs/DECISIONS.md docs/decisions" ;;
    *) echo "docs/$1.md $1.md .claude/docs/$1.md" ;;
  esac
}

# Print the first existing location of a governance document; fail when none exists.
governance_doc_path() {
  local candidate
  for candidate in $(governance_doc_candidates "$1"); do
    if [[ -f "$candidate" ]]; then
      echo "$candidate"
      return 0
    fi
    if [[ -d "$candidate" ]] && compgen -G "$candidate/*.md" >/dev/null; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

governance_file_mtime() { stat -f %m "$1" 2>/dev/null || stat -c %Y "$1" 2>/dev/null; }

# Modification time of a document; for an ADR directory, its newest record.
governance_doc_mtime() {
  local newest=0 file m
  if [[ -d "$1" ]]; then
    for file in "$1"/*.md; do
      m=$(governance_file_mtime "$file")
      [[ "${m:-0}" -gt "$newest" ]] && newest=$m
    done
    echo "$newest"
  else
    governance_file_mtime "$1"
  fi
}
