#!/usr/bin/env bash
#
# Claude Code Environment Setup
# One-command, reproducible bootstrap for a Claude Code development environment.
#
# Architecture (routing — nothing lives in one big file):
#   config/    what EXTERNAL tools to install (marketplaces, plugins, MCP servers)
#   home/      MY authored config -> SYMLINKED into ~/.claude/ (repo is the live source)
#   templates/ per-project doc scaffolding, COPIED into projects by /bootstrap
#
# Because home/ is symlinked, editing ~/.claude/rules/foo.md edits the repo file
# directly. Commit and it's synced. No drift, no sync-setup.sh needed.
#
# Usage:
#   ./setup.sh              # full install
#   ./setup.sh --check      # verify prerequisites only
#   ./setup.sh --dry-run    # print actions, change nothing
#   ./setup.sh --unlink     # remove symlinks this script created (restore backups)
#   ./setup.sh --rehearse   # practice install in a temp HOME, then remove it (not spaces or symlinked skills folders)
#
set -euo pipefail

# A rehearsal reuses the installed runtime; it never installs the runtime or capabilities.
if [[ "${1:-}" == "--rehearse" ]]; then
  # No __pycache__ from the installer's helper modules in the repo.
  exec env PYTHONDONTWRITEBYTECODE=1 python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/install-environment.py" "$@"
fi

# Dual-client configuration is the default. Legacy external installers are kept
# intact behind an explicit switch; they may download tools/start services.
if [[ "${1:-}" != "--external-tools" ]]; then
  exec python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/scripts/install-environment.py" --install-runtime --install-capabilities "$@"
fi
shift

# --- paths -------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_DIR="$SCRIPT_DIR/config"
HOME_DIR="$SCRIPT_DIR/home"
CLAUDE_HOME="${CLAUDE_HOME:-$HOME/.claude}"
BACKUP_DIR="$CLAUDE_HOME/backups/pre-setup-$$"

# Items under home/ to symlink into ~/.claude/ (dirs and files).
LINK_ITEMS=(CLAUDE.md settings.json rules skills agents commands hooks templates)

# --- flags -------------------------------------------------------------------
DRY_RUN=false; CHECK_ONLY=false; UNLINK=false
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=true ;;
    --check)   CHECK_ONLY=true ;;
    --unlink)  UNLINK=true ;;
    -h|--help) grep '^#' "$0" | sed 's/^# \{0,1\}//' | head -22; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 1 ;;
  esac
done

# --- output helpers ----------------------------------------------------------
info()  { printf '\033[0;34m[info]\033[0m  %s\n' "$*"; }
ok()    { printf '\033[0;32m[ ok ]\033[0m  %s\n' "$*"; }
warn()  { printf '\033[0;33m[warn]\033[0m  %s\n' "$*"; }
err()   { printf '\033[0;31m[fail]\033[0m  %s\n' "$*" >&2; }
run()   { if $DRY_RUN; then echo "  would: $*"; else "$@"; fi; }

detect_os() {
  case "$(uname -s)" in
    Darwin) echo macos ;; Linux) echo linux ;;
    MINGW*|MSYS*|CYGWIN*) echo windows ;; *) echo unknown ;;
  esac
}
OS="$(detect_os)"

# --- prerequisites -----------------------------------------------------------
require() {
  if command -v "$1" >/dev/null 2>&1; then ok "$1 found"; else err "$1 missing — $2"; return 1; fi
}
check_prereqs() {
  info "Checking prerequisites (OS: $OS)"
  local failed=0
  require node "install Node.js from https://nodejs.org" || failed=1
  require npm  "ships with Node.js" || failed=1
  require git  "install git" || failed=1
  require python3 "install Python 3" || warn "python3 recommended for python MCP servers"
  require uv   "https://docs.astral.sh/uv" || warn "uv recommended for python MCP servers"
  require gh   "https://cli.github.com" || warn "gh recommended for GitHub MCP"
  return $failed
}

# --- install stages ----------------------------------------------------------
install_cli() {
  info "Installing Claude Code CLI"
  command -v claude >/dev/null 2>&1 && ok "claude CLI already installed" \
    || run npm install -g @anthropic-ai/claude-code
}

read_list() {
  local f="$1"; [[ -f "$f" ]] || { warn "missing config: $f (skip)"; return 0; }
  grep -vE '^\s*(#|$)' "$f" || true
}

install_marketplaces() {
  info "Adding plugin marketplaces"
  local n=0
  while IFS= read -r mp; do [[ -z "$mp" ]] && continue
    run claude plugin marketplace add "$mp" && n=$((n+1)) || warn "marketplace failed: $mp"
  done < <(read_list "$CONFIG_DIR/marketplaces.txt")
  ok "processed $n marketplace(s)"
}

# 60s guard against hanging clones — portable across macOS (no `timeout` by default).
plugin_install() {
  if command -v timeout >/dev/null 2>&1; then run timeout 60 claude plugin install "$1"
  elif command -v gtimeout >/dev/null 2>&1; then run gtimeout 60 claude plugin install "$1"
  else run claude plugin install "$1"; fi
}
install_plugins() {
  info "Installing plugins"
  local n=0
  while IFS= read -r p; do [[ -z "$p" ]] && continue
    if plugin_install "$p"; then n=$((n+1)); else warn "plugin failed (non-fatal): $p"; fi
  done < <(read_list "$CONFIG_DIR/plugins.txt")
  ok "processed $n plugin(s)"
}

# Symlink each home/ item into ~/.claude/, backing up anything real that's there.
link_config() {
  info "Linking home/ config into $CLAUDE_HOME (symlink — repo stays the source)"
  run mkdir -p "$CLAUDE_HOME"
  for item in "${LINK_ITEMS[@]}"; do
    local src="$HOME_DIR/$item" dest="$CLAUDE_HOME/$item"
    [[ "$item" == templates ]] && src="$SCRIPT_DIR/templates"
    [[ -e "$src" ]] || { warn "home/$item not found — skip"; continue; }
    if [[ -L "$dest" && "$(readlink "$dest")" == "$src" ]]; then
      ok "$item already linked"; continue
    fi
    if [[ -e "$dest" || -L "$dest" ]]; then
      run mkdir -p "$BACKUP_DIR"
      warn "backing up existing $item -> $BACKUP_DIR/"
      run mv "$dest" "$BACKUP_DIR/"
    fi
    run ln -s "$src" "$dest"
    ok "linked $item -> home/$item"
  done
}

unlink_config() {
  info "Removing symlinks created by this script"
  for item in "${LINK_ITEMS[@]}"; do
    local dest="$CLAUDE_HOME/$item"
    local src="$HOME_DIR/$item"
    [[ "$item" == templates ]] && src="$SCRIPT_DIR/templates"
    if [[ -L "$dest" && "$(readlink "$dest")" == "$src" ]]; then
      run rm "$dest"; ok "unlinked $item"
    fi
  done
  warn "Backups (if any) remain under $CLAUDE_HOME/backups/ — restore manually."
}

# Optional per-environment finishing steps (e.g. starting plugin services).
# Lives in config/ so it's data, not baked into this orchestrator.
run_post_install() {
  local hook="$CONFIG_DIR/post-install.sh"
  [[ -f "$hook" ]] || return 0
  info "Running post-install steps ($hook)"
  if $DRY_RUN; then echo "  would: bash $hook"; else bash "$hook" || warn "post-install had non-fatal errors"; fi
}

install_mcp() {
  info "Configuring MCP servers"
  local src="$CONFIG_DIR/mcp.json" dest="$CLAUDE_HOME/.mcp.json"
  [[ -f "$src" ]] || { warn "no config/mcp.json (copy config/mcp.example.json to start)"; return 0; }
  run mkdir -p "$CLAUDE_HOME"
  if [[ -f "$dest" ]]; then warn "$dest exists — not overwriting; merge from $src manually"
  else run cp "$src" "$dest"; ok "wrote $dest (replace YOUR_*_HERE keys)"; fi
}

health_check() {
  info "Health check"
  command -v claude >/dev/null 2>&1 && ok "claude: $(claude --version 2>/dev/null || echo present)" || warn "claude not on PATH"
  printf '  marketplaces: %s   plugins: %s\n' \
    "$(read_list "$CONFIG_DIR/marketplaces.txt" | wc -l | tr -d ' ')" \
    "$(read_list "$CONFIG_DIR/plugins.txt" | wc -l | tr -d ' ')"
  local linked=0
  for i in "${LINK_ITEMS[@]}"; do [[ -L "$CLAUDE_HOME/$i" ]] && linked=$((linked+1)); done
  ok "$linked/${#LINK_ITEMS[@]} config items linked"
  [[ -f "$CLAUDE_HOME/.mcp.json" ]] && ok "MCP config present" || warn "no MCP config yet"
}

# --- main --------------------------------------------------------------------
main() {
  echo "=== Claude Code Environment Setup ==="
  if $UNLINK; then unlink_config; exit 0; fi
  check_prereqs || { err "Missing prerequisites — fix above and re-run."; exit 1; }
  $CHECK_ONLY && { ok "Prerequisite check complete."; exit 0; }

  install_cli
  install_marketplaces
  install_plugins
  link_config
  install_mcp
  run_post_install
  health_check

  echo
  ok "Setup complete. Launch Claude Code and run /mcp to verify servers."
  $DRY_RUN && warn "(dry-run: nothing was actually changed)"
}
main
