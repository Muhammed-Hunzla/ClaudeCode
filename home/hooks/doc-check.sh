#!/usr/bin/env bash
# SessionStart hook: if the working dir looks like a project (git repo or a known
# manifest) but is missing the governance docs, remind Claude to run /bootstrap.
# Clean-root layout: only README.md at root; everything else under .claude/.
# Silent for non-project dirs and fully-documented projects.
set -euo pipefail

is_project=false
[[ -d .git ]] && is_project=true
for m in package.json pyproject.toml requirements.txt Cargo.toml go.mod pom.xml build.gradle; do
  [[ -f "$m" ]] && is_project=true
done
$is_project || exit 0

missing=()
[[ -f README.md ]]                     || missing+=("README.md")
[[ -f .claude/AGENTS.md ]]             || missing+=(".claude/AGENTS.md")
[[ -f .claude/CHANGELOG.md ]]          || missing+=(".claude/CHANGELOG.md")
[[ -f .claude/docs/DECISIONS.md ]]     || missing+=(".claude/docs/DECISIONS.md")
[[ -f .claude/docs/ROADMAP.md ]]       || missing+=(".claude/docs/ROADMAP.md")
[[ -f .claude/docs/KNOWN_ISSUES.md ]]  || missing+=(".claude/docs/KNOWN_ISSUES.md")

if (( ${#missing[@]} > 0 )); then
  echo "[DOCS] This project is missing governance docs: ${missing[*]}"
  echo "[DOCS] Run /bootstrap to scaffold them (README at root, rest in .claude/)."
fi
