# Phase B: continuity, memory quality, walls and upkeep — design

Date: 2026-12-09 · Status: approved in discussion, awaiting spec review
Branch: `feat/project-context-both-clients` · Builds on Phase A (`2026-12-09-phase-a-enforcement-design.md`)
Research: `reports/Continuity memory and upkeep improvements.md` (+ notes in `research_notes/Continuity memory and upkeep improvements/`)

## 1. Goal

Bring the remaining features of the peer setup (`claude-work-kit`) into this dual-client
environment, improved with 2025-2026 research, so that:
- a fresh session in either client knows exactly where the last one stopped;
- work for different companies and clients is walled off, including people and notes;
- saved memory stays clean, current and trustworthy;
- per-prompt context costs ~150-300 tokens of pointers instead of ~1.4 KB of excerpts;
- the environment checks its own health daily and reports problems on the next session;
- always-loaded rules fit Codex's instruction budget.

One spec, one plan, one implementation run (user requirement: "plan it once and then implement it all once").

## 2. Scope

In scope (peer items 2-13 and all area improvements, as decided):

| # | Item | Section |
|---|---|---|
| 2-4 | Resume note, session-start card, Stop record check | §6 |
| 6 | Pointer-style context (+ Understand Anything code graph) | §7 |
| 7 | Automatic health check | §8 |
| 8 | Context-budget and report-format rules | §9 |
| 9 | Daily note and session log | §6 |
| 10 | Profile and people files | §4, §5 |
| 11 | Company walls | §4 |
| 12 | Small working principles | §9 |
| 13 | On/off switch for per-prompt lookup | §7 |
| B | Memory quality, capture hygiene, rule budget, conflict procedure, changelog discipline, checksums, self-test, practice install | §5, §8, §9 |

Out of scope (user decisions):
- **Keychain / 1Password secret helper (item 5)** — skipped ("skip this"). Secrets stay covered by the Phase A guard. Secret-name registry and rotation dates are therefore also out.
- **Wall hardening beyond guard + separate cabinet** — no mandatory OS sandbox, no managed/locked hook registration, no dev containers. The shell-command gap is recorded as a known issue (§4.6).
- Commits, pushes, PRs — only when the user asks.

## 3. Decisions taken in discussion

| Topic | Decision |
|---|---|
| Architecture | Extend the project-context engine with focused modules behind the existing hook dispatcher (approach A). No standalone per-feature scripts. |
| Wall layout | One folder per company: `~/Work/<Company>/` with a `.company` marker. |
| Personal space | Everything outside company folders; personal notes and people in `~/Work/Personal/`. Walls both ways. |
| Wall strength | Guard hook + separate cabinet (own `CLAUDE_CONFIG_DIR` / `CODEX_HOME`) per company. |
| People | Live inside their company's wall (`<space>/people/`). |
| Rules budget | Trim to < 24 KB, move detail to on-demand skills, AND raise Codex `project_doc_max_bytes` to 64 KiB. |
| Resume Stop check | Send back once, then a visible warning. |
| Health check | Daily LaunchAgent + quick check at session start when the last result is > 24 h old. |
| Changelog | Built-in enforcement (verify gate + Stop check + doc-check); no towncrier. |
| Code graph | Understand Anything code graph is a third pointer source; never auto-rebuilt. |

## 4. Spaces and walls

### 4.1 Layout
- Company space: `~/Work/<Company>/` containing `.company` (TOML: `id = "acme"`, `name = "Acme"`), the company's repos, `people/`, `notes/`, `notes/daily/`.
- Personal space: any path not under a company folder. Personal notes/people: `~/Work/Personal/` (marker `id = "personal"`, `kind = "personal"`).
- Profile: `~/.project-context/profile.md` — about the user (preferences, goals, working style), no client data; loaded in every space.
- 2026-12-10: user decision — profile is per space and never crosses spaces (Personal only). This supersedes "loaded in every space" above: a company's profile holds only that company's confirmed profile facts, the personal profile only personal ones, and a walled space's profile is empty. The per-space file `~/.project-context/profiles/<space>.md` (`knowledge.profile_path` / `PROFILE_FILE`) replaces the single `profile.md`.
- Space list (source of truth): derived by scanning `~/Work/*/.company`; the root `~/Work` is configurable (`~/.project-context/config.toml: work_root`).
- `project-context space new <id> [--name]` creates folder, marker, subfolders, generated settings (§4.4) and a direnv `.envrc` (§4.5). `project-context space list` shows spaces.

### 4.2 Active space (`spaces.py`)
- `active_space(cwd, project_dir=None) -> Space` walks up from the realpath of `cwd` (Claude: `CLAUDE_PROJECT_DIR` preferred) to the nearest `.company` entry; none = personal. Only a legitimate marker (valid, in a direct child of the work root, id unique) gives a real space; any other entry is walled as `invalid:<folder>` (see section 13).
- Pinned per session in the state store `~/.project-context/spaces.sqlite`, set on the first tool call; a damaged pin seals the session (ADR 0010). If a later tool call's `cwd` resolves to a different space, every tool call is denied with a message naming both spaces.
- `Space` exposes `id`, `kind` (company|personal), `root`, `people_dir`, `notes_dir`, `daily_dir`.

### 4.3 Wall guard (`wall_guard.py`, inside `tool_guard.check`, fail closed)
- Path extraction per tool: Read/Edit/Write/MultiEdit/NotebookEdit `file_path`; Glob/Grep `path` (default cwd); Bash/Codex shell via `shell_words` path-like tokens; Codex `apply_patch` `*** Update/Add/Delete File:` headers; MCP file tools `path`/`paths`.
- Canonicalise: expand `~`, join relative paths to the payload `cwd` (not the hook process cwd), `os.path.realpath`; compare with `Path.is_relative_to` on realpath'd roots. Deny if the literal OR resolved path is in a foreign space.
- Company session: deny anything outside its root except an allowlist of toolchain/system read paths (`/usr`, `/opt/homebrew`, `/Library/Developer`, language caches under `~/.cache`, `~/.npm`, `~/.cargo`, `~/.rustup`, `~/.pyenv`, `~/.local/share/uv`, scratch roots from `shell_words.SCRATCH_ROOTS`). Personal session: deny any path under a company root. Whenever any company or walled space exists, a personal session also denies unparseable path forms, as below (user decision 2026-12-10).
- In company sessions, and in personal sessions while any company or walled space exists (user decision 2026-12-10), unparseable path forms (`eval`, `bash -c`/`sh -c`, `$(…)`/backticks or variables in a path position) are denied with an explanation.
- 2026-12-09: user decision — shell commands are checked with an allow-list; anything not plainly safe is 'can't tell' and denied in company sessions.
- Reuses `shell_words`, `tool_guard.WRITE_TOOLS`, `git_tools`; no duplicated parsing.

### 4.4 Generated client settings per company (from the space list)
- Claude Code `<company>/.claude/settings.json`: `permissions.blockReadsOutsideWorkingDirectories: true`, `blockWritesOutsideWorkingDirectories: true`, `deny` Read/Edit/`Cd` rules for every other space root and `~/Work/Personal`. No sandbox block (user decision).
- Codex: a named permission profile per company in `~/.codex/config.toml` (`":root" = "deny"`, `":minimal" = "read"`, company root `write`, other spaces `deny`), selected by `<company>/.codex/config.toml`. If Codex rejects permission profiles at install time, fall back to `sandbox_mode = "workspace-write"` with the company root as the workspace and record it in KNOWN_ISSUES.
- All generated entries are installer-owned (journaled, removed by `--unlink`).

### 4.5 Separate cabinet per company
- `<company>/.envrc` (direnv) exports `CLAUDE_CONFIG_DIR=~/.claude-spaces/<id>` and `CODEX_HOME=~/.codex-spaces/<id>`; the installer seeds each with the shared rules/skills/hooks links and per-space MCP config so behaviour is identical, while transcripts, history and logins are separate.
- Hooks and the engine must read `CLAUDE_CONFIG_DIR` / `CODEX_HOME` (never hard-code `~/.claude` / `~/.codex`) — audit and fix every hard-coded path.
- If direnv is missing, `space new` prints the one-line shell alternative and the health check flags it.

### 4.6 Memory isolation
- Retrieval, start card, daily notes, people lookup and the global project list are filtered to projects whose root is inside the active space.

### 4.7 Known limits (go to KNOWN_ISSUES)
- A shell command that builds a path at run time can bypass the guard (no OS sandbox by user choice).
- Codex docs do not state whether permission profiles cover `apply_patch`; the guard covers it and the self-test checks it.

## 5. Memory quality (engine: `knowledge.py`, `storage.py`, `ingest.py`, `retrieval.py`)

1. Dedupe: normalised text (lowercase, whitespace-collapsed, punctuation-trimmed) → SHA-256 `content_key` with a store-wide UNIQUE index. Near-duplicates: character-3-gram Jaccard ≥ 0.9 against same-kind current records → merge (append evidence/provenance, never let empty fields overwrite filled ones). Short (< 6 chars) or low-entropy texts skip the fuzzy step.
2. Newest fact wins: records may carry a `subject_key` (e.g. `status:<thing>`, `owner:<thing>`, `deploy_target:<project>`) plus `valid_from`/`valid_to`. A partial UNIQUE index allows one current row per `subject_key`. A newer fact closes the older (`valid_to = new.valid_from`, kept as history); an older fact arriving late is stored already closed.
3. Levels: `proposed` | `observed` | `confirmed`. `observed` = machine evidence (test results, verify proofs, diffs) written by hooks, never by the model. Ranking prefers confirmed > observed > proposed.
4. Condensing: when a topic's current records exceed ~200 lines, build a summary record citing its members; rebuild only when a member changes (content hash of members).
5. Capture hygiene: changed files logged as paths only (including shell-made changes via git porcelain diff of the turn snapshot); prompts over a cap keep head + tail with a marker; any chunk still matching secret rules after redaction is quarantined (not indexed) and counted for the health check.
6. Forget: `project-context forget <record-id|person>` deletes the record(s) and their source chunks/events; logs only the id and time.
7. Profile and people: profile assembled only from confirmed records tagged `profile`, capped (≤ 2 KB) and loaded every session; people files `<space>/people/<name>.md` with a `Scope:` line, loaded only via retrieval.

Schema changes ship as idempotent migrations with a backup before migrating.

## 6. Continuity and session log

### 6.1 Resume note (`continuity.py`)
- Path: `<project>/.project-memory/resume/<branch>.md` (git-ignored; branch name sanitised), mirrored into the store.
- Header written by the hook: branch, HEAD short sha, UTC time, client, session id. Body headings (model-written): `Goal`, `Done`, `In flight`, `Next step`, `Exact commands`, `Open questions`.
- Keep the last 5 versions; a session may not overwrite a note whose header session is newer than its own start.

### 6.2 Session-start card
- ~2,000 characters max (fits Claude 10,000-char and Codex ~2,500-token caps), by `source`:
  - startup: space + branch, resume note (truncated), uncommitted changes count, open questions, health failures, code-graph pointer/staleness, "lookups paused" if off.
  - resume: resume `Next step` + changes since the session's last turn.
  - clear / compact: the full resume note.
  - fork: the parent session's note (Codex subagents share the parent session id; Claude via resume/fork source).

### 6.3 Stop record check
- At UserPromptSubmit, snapshot (reuse `verify_gate` turn snapshot: porcelain hash, HEAD) + resume note mtime.
- At Stop, order: verify gate → record check → extraction gate. Each blocks at most once per turn.
- Record check blocks once when source files changed this turn and the resume note did not; second time passes with a visible warning. Skips docs-only and no-change turns.
- Also checks the changelog line (§9.4) in the same single block.

### 6.4 Session log and daily note (`session_log.py`)
- Each turn (Stop hook, deterministic, no model call): time, space, project, branch, changed paths, new commits, verify result, resume-updated flag → `session_log` table.
- Daily note `<space>/notes/daily/YYYY-MM-DD.md` regenerated from the log + `Done` lines of resume notes touched that day. Personal work → `~/Work/Personal/notes/daily/`.

## 7. Context on every prompt (`retrieval.py`, `routing.py`, `hooks.py`)

1. Pointers: ≤ 5 lines `kind · title · level · locator` where locator is `fetch:<id>`, `path#Heading Lstart-Lend`, or a code-graph node `file › symbol · layer · Lstart-Lend`.
2. Show-once per session: shown-set keyed by client+session; reset on SessionStart `startup|clear|compact` and on `PostCompact`; kept on `resume`; copied on `fork`.
3. Gating: skip slash commands, acknowledgements, and prompts < 25 chars measured after stripping pasted blocks (`<pasted_content…>`); inject nothing when the best score is below threshold; inject nothing when no result qualifies. Thresholds are configurable and tuned against ≥ 30 of the user's real prompts during implementation.
4. Repo docs index: README, AGENTS.md, ADRs, KNOWN_ISSUES, ROADMAP, PROJECT_CONTEXT chunked by H2/H3 with heading-path prefix; refreshed on mtime change; files already auto-loaded by both clients excluded.
5. Ranking: FTS5 `bm25` with title weight 4.0 / body 1.0; level and kind boosts (decision/confirmed > raw events); reciprocal rank fusion (k = 60) across memory, docs and code-graph lists; always space-filtered.
6. Code graph: when `<project>/.ua/knowledge-graph.json` exists, index node names, summaries, file paths and layers as a pointer source; start card points at the layer overview. Staleness (graph commit vs HEAD, changed-file count) is a health check; never auto-rebuild (token cost) — suggest `/understand`.
7. On/off: `.project-memory/context-off` (project), `~/.project-context/context-off` (global), `PROJECT_CONTEXT_OFF=1` (env); the start card says when paused.

## 8. Health, installer and self-maintenance

### 8.1 Health (`health.py`, `project-context doctor [--check NAME] [--no-network]`)
Named checks: hooks registered (both clients); Codex hook trust; hook commands executable; MCP reachable; checksums; memory map freshness; code-graph freshness; rule budget; quarantined secrets present; wall settings per company; cabinet (direnv/env) per company; LaunchAgent alive; extraction backlog. Non-zero exit on failure. Results → `~/.project-context/health.json`; the start card shows failures with their fix command; session start runs a quick check when the result is > 24 h old.

### 8.2 Daily LaunchAgent
`~/Library/LaunchAgents/<label>.plist` with `StartCalendarInterval` (daily), `RunAtLoad`, explicit `PATH`, absolute log paths, `ProcessType=Background`. Install: `launchctl bootout` (ignore errors) then `bootstrap gui/$UID`; `--unlink`: `bootout` and delete only if the plist hash matches the journal. Never `launchctl disable`. If the user turns it off in System Settings, report, do not re-enable.

### 8.3 Checksums
Manifest of installer-owned items: symlinks → recorded target + source hash; copied files → SHA-256 (chunked, Python 3.9); merged JSON/TOML entries → hash of the canonical owned entries only. Drift classes: missing, retargeted, replaced-by-file, dangling, source-changed, user-edited.

### 8.4 Self-test (`project-context selftest`)
Throwaway HOME; feeds every hook synthetic payloads for both clients; asserts JSON output shape, exit codes, time limits, guard denials (secret, `rm -rf`, wall crossings incl. Codex `apply_patch`), and that no hook fails open.

### 8.5 Practice install (`./setup.sh --rehearse`)
Copies owned paths into a temp HOME, runs the real install there (LaunchAgent steps stubbed), prints diffs, runs the self-test, then `--unlink` and asserts the tree matches the original.

### 8.6 Installer stability
Hook command strings stay byte-identical across versions (Codex trust is hash-based). New installer-owned entries: Codex `project_doc_max_bytes = 65536` (unless user-set), LaunchAgent, space settings, cabinets. All journaled, `--unlink`-removable, Python 3.9-compatible.

## 9. Rules and records

1. Budget: always-loaded `home/rules/*.md` < 24 KB (today 47,142 bytes). Keep each rule's core "must" lines; move how-to detail into on-demand skills; hook-enforced rules shrink to one line + pointer; most critical rules first. Size check warns at 24 KB, fails at 32 KB (doc-check + health).
2. New `home/rules/principles.md` (short): find a way yourself before handing back; verify with a second method before calling something broken or missing; time-varying facts from a live source; every check includes a failing case; tag test data and prove removal; record the deploy target; the one scope exception (fix a bug seen on the screen being tested, and report it); context budget (long output to files; code graph before repo-wide search; fresh session after two failed attempts or a task switch); report format Done / Proof / Not verified / Needs you / Next.
3. Conflict procedure (in `code-quality.md` single-source section): when two files disagree, find the source, fix the copy, add a dated correction note.
4. Changelog discipline: entry only after the verify gate passes; one `- [Area] …` line per change; reversals are new lines naming the earlier date. Enforced by the record check (§6.3) and doc-check format checks.

## 10. Prerequisite fix: reuse checkpoint for subagents

A subagent's reuse-preflight receipt must satisfy the gate for that subagent's writes. Bind receipts to the parent session's current turn when the hook payload identifies a subagent (Claude: subagent/agent fields or transcript path; Codex: subagent hooks already carry the parent session id). Regression test: a receipt recorded inside a subagent turn unblocks that subagent's Write.

## 11. Build order and safety

1. Rules budget + reuse-checkpoint fix
2. `spaces` + wall guard + generated settings + cabinets
3. Memory quality (migrations with backup)
4. Continuity + session log + changelog check
5. Context (pointers, show-once, gating, docs index, ranking, code graph, switch)
6. Health, LaunchAgent, checksums, self-test, practice install
7. Rule files, docs (README, AGENTS.md, PROJECT_CONTEXT.md, ADRs, KNOWN_ISSUES, ROADMAP, CHANGELOG)

Safety: guard and hook code is developed in an isolated copy and swapped into the live editable install in one command with backup + auto-rollback (smoke test: harmless Read allowed, `rm -rf src` denied). TDD for every module. No commits unless asked.

## 12. Acceptance criteria

- Walls: in a test company space, Read/Edit/Write/Glob/Grep/Bash/`apply_patch` on another space or `~/Work/Personal` are denied in both clients; same-space paths allowed; toolchain reads allowed; `cd` into another space mid-session denies; symlink and `..` tricks denied; personal session cannot touch company paths. Retrieval never returns another space's records.
- Cabinets: inside a company folder the client uses that company's config dir (verified by env in a hook payload or `claude/codex` status).
- Memory: inserting the same fact twice yields one row; a 90%-similar fact merges evidence; a newer `subject_key` fact closes the old one; an older late fact is stored closed; `observed` only from hooks; `forget` removes record + source chunks; secret-looking chunk is quarantined and not searchable.
- Continuity: start card ≤ 2,000 chars and source-specific; Stop blocks exactly once when source changed without a resume update, then warns; docs-only turns are not blocked; resume note history keeps 5 versions; daily note regenerates from the log.
- Context: injection ≤ 5 pointer lines; an item is not repeated in a session; reset after clear/compact; prompts "ok", "/foo", or < 25 chars inject nothing; doc headings and code-graph nodes appear as pointers; switch files/env pause injection and the card says so.
- Health: `doctor` exits non-zero on each seeded failure; failures appear on the next start card; LaunchAgent installs, runs, and `--unlink` removes it; checksums classify each drift type.
- Self-test and rehearsal pass in a temp HOME; rehearsal leaves no residue after `--unlink`.
- Rules: always-loaded rules < 24 KB; size check fails at 32 KB; Codex limit set to 64 KiB unless user-set.
- Reuse gate: subagent receipt unblocks subagent writes.
- All package and installer suites green; ruff/format/mypy clean; installer compiles on Python 3.9; doc-check clean; live checks in both clients recorded.

## 13. Edge cases

- No `~/Work` yet: everything is personal; walls inactive; health notes it once.
- Stray `.company` markers (nested inside a company or personal folder, outside the work root, a duplicate id, or one claiming the personal id outside `~/Work/Personal`) are walled off: the folder resolves to `invalid:<folder>`, and for duplicate ids every folder sharing the id is invalid. Health warns. (2026-12-09: changed by user decision after review - stray markers are walled off; this replaces 'nearest wins'.)
- Repos symlinked into a company folder: realpath decides the space.
- Detached HEAD / no git: resume note keyed `detached-<sha>` / `no-git`; record check skipped without git.
- Very large repos: snapshots use porcelain hashes, not file reads.
- Hook time budgets: start card and context injection must finish well inside the client timeouts; heavy work (doc indexing, condensation) is incremental and cached.
- Codex subagents share the parent session id; Claude subagents identified per §10.

## 14. Risks and assumptions

- Assumes direnv (or the printed shell alternative) for cabinets.
- Codex permission-profile behaviour for `apply_patch` and symlinks is undocumented; mitigated by guard + self-test.
- Gating/similarity thresholds are design choices; tuned during implementation on real prompts.
- macOS 13+ shows a one-time "Background item added" notice for the LaunchAgent.

Confidence: ~85% — requirements are settled by explicit decisions; remaining uncertainty is in undocumented client behaviour (Codex profiles, subagent payload fields) and threshold tuning, each with a fallback or test.
