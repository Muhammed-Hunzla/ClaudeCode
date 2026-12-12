# Phase A: enforced secrets, verification and scope protection

Status: design approved in conversation 2026-12-09; awaiting written-spec review.
Source research: `reports/AI coding setup improvements.md` (ranks 1, 2, 3, 5 and part of 11).
Phases B (memory engine), C (rules and records) and D (installer) get their own specs.

## Goal

Turn three advisory rules into behaviour that Claude Code and Codex enforce through
hooks and settings, in every project, with one shared implementation:

1. Secrets never get written into files or commands, and secret-revealing commands are blocked.
2. A turn that changed source files cannot end until the project's check has run and passed,
   unless the assistant states it is blocked; tests may not be silently weakened.
3. Destructive commands are refused and redirected to a recoverable alternative.

## Scope

In scope:
- New modules in `packages/project_context/src/project_context/`: `secret_guard.py`,
  `command_guard.py`, `verify_gate.py`, and `shell_words.py` (shared command parsing).
- Hook dispatch changes in `hooks.py` (PreToolUse, UserPromptSubmit, Stop).
- `ingest.redact()` delegating to `secret_guard`.
- Installer (`scripts/install-environment.py`) owned entries for settings listed below.
- CLI subcommand `project-context verify-command`.
- Rule text updates in `home/rules/secrets.md`, `verification.md`, and a scope note
  (never revert deliberate earlier changes; use `_to_delete/`), plus KNOWN_ISSUES/CHANGELOG.

Out of scope (later phases or not planned):
- Claude Code Seatbelt sandbox configuration and credential mask mode.
- A Keychain helper command (`kit-secret`-style); the rule text points to `security` / `op run`.
- Pointer-style prompt packets, memory dedup, capture changes (Phase B).
- Rule trimming, size budgets, changelog fragments (Phase C).
- Atomic installer writes and removing the `~/.claude.json` write (Phase D).
- Mutation testing and CI integration.

## Decisions (from brainstorming)

| Topic | Decision |
|---|---|
| Detector | Built-in Python rules always on; gitleaks used in addition when installed; installer offers `brew install gitleaks`, never requires it |
| Verify hook | Runs the project's check only when source files changed this turn; max 3 send-backs per turn; `BLOCKED:` escape; proof file |
| Tests | Weakening check at finish; each weakening needs a `TEST-CHANGE: <reason>` line or must be undone |
| Destructive commands | Denied with the exact `_to_delete/` or `git stash` alternative; temp, cache and build folders stay deletable |
| Retention | Claude Code `cleanupPeriodDays: 14`; `/feedback` and survey transcript sharing off |

## Architecture

All logic runs inside the existing single hook command (`project-context hook --client <c>`),
which both clients already call for every event.

```
PreToolUse
  1. secret_guard.check_tool_call(payload)   -> deny with rule names (never values)
  2. command_guard.check(payload)            -> deny destructive / secret-revealing commands
  3. reuse_gate.check_reuse_preflight(...)   -> existing behaviour
UserPromptSubmit
  existing context lookup + turn snapshot (git stash create, or HEAD)
Stop
  1. verify_gate.check(...)                  -> block with reason, or allow
  2. extraction stop_gate (existing)
```

Steps 1 and 2 of PreToolUse are pure functions with no database access, so they run in every
folder, enrolled in project-context or not. They run before project resolution.

## Components

### shell_words.py (shared)

Extracted from `reuse_gate._unquoted` and its regex constants. Provides:
- `unquoted(command) -> str`: removes quoted literals unless a shell re-executes them
  (`bash -c`, `sh -c`, `eval`, `source`) or they contain `$(` or backticks.
- `redirect_targets(command) -> list[str]`, `is_scratch_path(path) -> bool`.
- `segments(command) -> list[str]`: splits on `;`, `&&`, `||`, `|`, newlines (outside quotes).

Consumers: `reuse_gate` (refactored to import it, no behaviour change) and `command_guard`.

### secret_guard.py (shared rule set)

Rules (each has a name, a compiled pattern, and an optional entropy floor):
- `private-key`: `-----BEGIN (RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----`
- `aws-access-key`: `\b(AKIA|ASIA)[0-9A-Z]{16}\b`
- `github-token`: `\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b`, `\bgithub_pat_[A-Za-z0-9_]{60,}\b`
- `slack-token`: `\bxox[abposr]-[A-Za-z0-9-]{10,}\b`
- `stripe-key`: `\b(sk|rk)_(live|test)_[A-Za-z0-9]{16,}\b`
- `google-api-key`: `\bAIza[0-9A-Za-z_-]{35}\b`
- `openai-key`: `\bsk-(proj-)?[A-Za-z0-9_-]{20,}\b`
- `anthropic-key`: `\bsk-ant-[A-Za-z0-9_-]{20,}\b`
- `jwt`: three base64url segments starting `eyJ`
- `bearer-token`: `Bearer\s+[A-Za-z0-9._~+/-]{20,}`
- `assigned-secret`: a key named like password/passwd/secret/token/api_key/apikey/access_key
  assigned (`=` or `:`) a value of 12+ characters with Shannon entropy >= 3.5 bits/char

Allowlist: values that are placeholders (`xxx…`, `changeme`, `example`, `dummy`, `test`,
`<…>`, `${…}`, `your-…`, all one repeated character) are never matches.

Two strictness modes share the same rules:
- **block** mode (hooks): `assigned-secret` needs a 12+ character value with entropy >= 3.5,
  to keep false positives rare.
- **strict** mode (memory redaction): `assigned-secret` matches any non-placeholder value,
  matching today's `ingest.redact` behaviour (for example `api_key=supersecretvalue`).

API:
- `scan(text, strict=False) -> list[Finding]` where `Finding = (rule, start, end)`; no secret
  values are returned.
- `redact(text) -> str` replaces each strict-mode finding with `[REDACTED:<rule>]`.
- `scan_gitleaks(text) -> list[str] | None`: runs `gitleaks stdin --no-banner --report-format json`
  with a 5-second timeout when `gitleaks` is on PATH; `None` when unavailable.
- `check_tool_call(payload) -> Decision | None`: extracts the content to scan:
  - Claude `Write.content`, `Edit.new_string`, `MultiEdit.edits[].new_string`,
    `NotebookEdit.new_source`; Bash/`exec_command`/`shell` command text.
  - Codex `apply_patch`: only lines added by the patch (`+` lines, excluding `+++`).
  - Denies edits whose target path is `.env` or `.env.*`, except `.env.example`,
    `.env.sample`, `.env.template`.
  - Skips scanning content written to `.env.example`-style templates.

`ingest.redact()` delegates string redaction to `secret_guard.redact()`, keeping its existing
dictionary-key redaction (`SECRET_KEY`) and PEM handling semantics. Stored placeholders
change from `[REDACTED]` to `[REDACTED:<rule>]`; existing tests are updated to match.

### command_guard.py

Works per command segment on `shell_words.unquoted(command)`.

Destructive (denied with an alternative in the reason):

| Pattern | Alternative given |
|---|---|
| `rm` with `-r`/`-R`/`-rf`/`-fr`/`--recursive` | `mkdir -p _to_delete && mv <paths> _to_delete/` |
| `git reset --hard` | `git stash push -u -m "<reason>"` |
| `git clean -f…` | move the untracked files to `_to_delete/` |
| `git checkout -- <path>`, `git checkout .` | `git stash push -- <path>` |
| `git restore <path>` without `--staged` | `git stash push -- <path>` |
| `git push --force` / `-f` / `--force-with-lease` | ask the user to push |

Allowed `rm` targets: every path argument resolves under a scratch root (temp directories)
or its final component is one of `node_modules`, `dist`, `build`, `.venv`, `venv`,
`__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, `coverage`, `.next`, `target`,
`_to_delete`. A single `rm` of a file without `-r` is allowed.

Secret-revealing (denied): `printenv`; `env` with no arguments; `cat`/`less`/`more`/`head`/
`tail`/`bat` of a `.env` or `.env.*` file (templates allowed); `security find-generic-password`
or `find-internet-password` with `-w`/`-g`; `op read`; `op run … --no-masking`;
`dotenvx get`/`decrypt`; `git commit`/`git push` with `--no-verify`.

Writing into `.env`/`.env.*` from the shell is denied (templates allowed): redirect targets,
`tee` arguments, the destination of `cp`/`mv`, and files given to `sed -i`.

Re-executed shells are checked recursively: the argument of `bash -c`/`sh -c`/`zsh -c`, the
rest of an `eval`, and the body of `$(...)` and backtick substitutions.

`_to_delete/` ignore: the existing SessionStart `gitignore-guard.sh` adds `/_to_delete/` to the
project's precise ignores, so the guard itself stays side-effect free.

### verify_gate.py

Turn snapshot (UserPromptSubmit): if the cwd is inside a git work tree, store
`{turn_id, base}` where `base` is `git stash create` output or `HEAD` when clean, keyed by
`client:session` in `sync_state`. Non-git folders store nothing.

At Stop:
1. Load the snapshot; none means allow.
2. Changed files = `git diff --name-only <base>` plus untracked files from
   `git ls-files --others --exclude-standard`. Source files are those not matching
   documentation/config patterns (`*.md`, `*.txt`, `docs/**`, `.github/**`, `*.json`,
   `*.toml`, `*.yaml`, `*.yml`, lock files, `CHANGELOG*`, `LICENSE*`). No source change means allow.
3. Escape hatch: if `last_assistant_message` contains a line starting `BLOCKED:`, allow and
   record the reason in the proof file.
4. Weakening scan over changed test files (`test_*.py`, `*_test.py`, `*_test.go`,
   `*.test.*`, `*.spec.*`, files under `tests/`, `test/`, `__tests__/`, `spec/`):
   - a test file deleted;
   - a test function/case removed (Python `def test_`, JS/TS `it(`/`test(`, Go `func Test`);
   - assertion count lowered (`assert`, `expect(`, `assertEqual`-style, `t.Error`/`t.Fatal`);
   - a new `pytest.mark.skip`/`xfail`, `.skip(`, `.only(`, `xit(`, `@Disabled`, `t.Skip(`.
   Each finding must be matched by a `TEST-CHANGE:` line in `last_assistant_message`,
   otherwise it counts as a failure.
5. Check command: the per-project command saved with `project-context verify-command`,
   else auto-detected in this order: `package.json` `scripts.test` (`npm test` or the
   lockfile's package manager), `pyproject.toml`/`pytest.ini`/`setup.cfg` with pytest
   (`pytest -q`), `Makefile` with a `test:` target (`make test`), `Cargo.toml`
   (`cargo test`), `go.mod` (`go test ./...`). None found: one reminder per session via
   `systemMessage`, then allow.
6. Run the command in the project root with a timeout (default 300 seconds), stdin closed,
   output captured and redacted with `secret_guard.redact`.
7. Write `.project-memory/proofs/YYYY-MM-DD-HHMMSS-<client>.md` with the command, exit code,
   duration, changed source files, weakening findings, and the last 200 output lines.
8. Decide:
   - pass and no unexplained weakening: allow, `systemMessage` names the proof file;
   - fail or unexplained weakening: block with a short reason and the proof path, and
     increment the per-turn counter;
   - counter already at 3, or `stop_hook_active` with the counter at the cap: allow with a
     visible "not verified" warning;
   - timeout: allow with "not verified: timed out after N s".

Proof files live under the already-ignored `.project-memory/`, so they never enter git.

### CLI

`project-context verify-command <project> "<command>" [--timeout SECONDS]` saves the command
and optional timeout (default and maximum 300 seconds, `STOP_BUDGET_SECONDS`, for every
client; a larger `--timeout` or a blank command is rejected with an error);
`project-context verify-command <project> --clear` removes them; with no command it prints the
current or auto-detected command and timeout. The 300-second cap keeps at least 60 seconds of
the 360-second Stop hook budget for capture and context maintenance after the check.

## Installer (owned entries, removed by `--unlink`)

Claude Code `~/.claude/settings.json`:
- `permissions.deny`: `Read(.env)`, `Read(.env.*)`, `Read(!.env.example)`, `Read(!.env.sample)`,
  `Read(!.env.template)`, the same five for `Edit`, plus `Read(//**/*.pem)`, `Read(//**/*.key)`,
  `Read(~/.ssh/**)`, `Read(~/.aws/**)`, `Read(~/.config/gh/**)`. The `.env` rules are unanchored
  because Claude Code's `!` carve-outs cannot negate `//`-anchored rules.
- `cleanupPeriodDays: 14` (only if the user has not set a value).
- `env.DISABLE_FEEDBACK_COMMAND = "1"`, `env.CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY = "1"`
  (only if unset).
- The owned PreToolUse handler gets `"onFailure": "block"`; the owned Stop handler gets
  `"timeout": 360`.

Codex `~/.codex/config.toml`:
- A managed `[shell_environment_policy]` block with `ignore_default_excludes = false`,
  written only when no such table exists (detected with `toml_paths`).
- The owned Codex Stop entry gets `"timeout": 360` (confirmed below).

Confirmed handler fields (Task 0), from https://code.claude.com/docs/en/hooks and
https://learn.chatgpt.com/docs/hooks:
- Claude Code `onFailure`: documented, values `"continue"` / `"block"`, minimum Claude Code
  2.1.295; `"block"` makes a hook failure (cannot start, exit other than 0 or 2, timeout,
  invalid output) act like exit code 2. It has no effect on `Stop`, `SubagentStop`,
  `TaskCompleted`, `TeammateIdle` or async hooks, so it is set on the PreToolUse handler only.
- Claude Code `timeout`: documented, in seconds, default 600 for command hooks, no lower
  default for `Stop`; `"timeout": 360` on the owned Stop handler is valid.
- Codex `timeout`: documented, in seconds, on command and MCP tool handlers.
- Codex default hook timeout: 600 seconds ("most hooks"); no separate `Stop` default. The
  per-handler field exists, so the owned Codex Stop entry gets `"timeout": 360`; the check
  itself is capped at `STOP_BUDGET_SECONDS` (300) for both clients.
- Codex notes: a PreToolUse error, timeout or malformed response can let the tool run, so
  Codex has no `onFailure` equivalent; the guards must deny on their own errors.

The verify gate applies in every project the hook resolves, because the turn snapshot, block
counter and proof files live in the project store. Any git working tree the user opens is
auto-registered, so in practice the gate covers every repository; it runs repository-defined
test commands outside the client's permission prompt and sandbox (ADR 0007).

gitleaks: if missing and Homebrew exists, the installer prints the one command to install it
(`brew install gitleaks`) and continues; `--check` reports it as optional.

Every value the installer adds is recorded in the journal; `--unlink` removes only values
that still equal what it added.

## Error handling

| Failure | Behaviour |
|---|---|
| `secret_guard` or `command_guard` raises | Deny the tool call: "guard unavailable" (fail closed) |
| gitleaks missing, times out or errors | Built-in rules decide alone; no block from gitleaks |
| Hook process crashes in Claude Code PreToolUse | `onFailure: "block"` denies the call |
| Reuse gate store error | Unchanged: allow with a visible warning |
| `verify_gate` raises | Allow, with "verification unavailable: <error class>" |
| Check command not found or timed out | Allow with "not verified" and the reason |
| Proof directory unwritable | Decision still applies; message says the proof was not saved |

## Acceptance criteria

1. A Write, Edit, MultiEdit, Bash command or Codex patch containing any rule's sample secret
   is denied in both clients; the reason names the rule, never the value.
2. Placeholders and `.env.example` content are not denied.
3. Editing `.env`/`.env.local` is denied; editing `.env.example` is allowed.
4. `printenv`, `cat .env`, `security find-generic-password -w`, `op read` and
   `git commit --no-verify` are denied; `echo "printenv"` (quoted data) is allowed.
5. `rm -rf src` is denied with a `_to_delete/` alternative; `rm -rf node_modules dist`
   and `rm file.txt` are allowed; `git reset --hard` is denied with a stash alternative.
6. A turn that edits a source file in a project whose check fails is sent back, at most
   3 times, then allowed with a "not verified" warning.
7. A turn whose check passes ends normally and a proof file exists with the exit code.
8. Removing an assertion or adding a skip marker is sent back unless a `TEST-CHANGE:` line
   explains it; a `BLOCKED:` line always lets the turn end.
9. Turns that change only docs/config, or run outside git, are never blocked.
10. Memory redaction uses the same rules: a sample secret captured in a prompt is stored as
    `[REDACTED:<rule>]`.
11. The installer adds the settings listed above for both clients, keeps the user's existing
    entries, is idempotent, and `--unlink` removes exactly what it added.
12. All existing package and installer tests still pass; ruff, ruff format and mypy are clean;
    the installer still compiles on system Python 3.9.
13. Live check in both clients: a denied secret write and a sent-back failing check, observed
    in a real session.

## Edge cases

- Secrets split across a heredoc or a `bash -c` string: `bash -c` content is scanned in full
  because `shell_words` keeps re-executed quotes.
- Very large Write content (over 1 MB): scanned in full by the built-in rules; gitleaks skipped.
- Binary or NotebookEdit content: only text fields are scanned.
- Long-running test suites: 300 seconds is both the default and the cap; a suite that needs
  longer should get a faster per-project `verify-command` (for example a smoke subset).
- Monorepos: the check runs at the git top level; a per-project command can `cd` into packages.
- Parallel sessions on one repo: snapshots are per `client:session`, so each turn is compared
  with its own baseline.
- Hand-written changes by the user during the turn are included in the diff; the gate still
  only checks, it never reverts anything.

## Reuse map

| Responsibility | Single home | Consumers |
|---|---|---|
| Secret patterns, allowlist, redaction | `secret_guard.py` | PreToolUse hook, `ingest.redact`, `verify_gate` output redaction |
| Quote-aware shell parsing | `shell_words.py` (moved out of `reuse_gate.py`) | `reuse_gate`, `command_guard` |
| Owned settings entries and removal | installer journal (`extraction_permissions`-style helper generalised) | Claude settings, Codex config |
| Git work-tree detection | `git_tools.py` (`run`, `toplevel`) | `hooks._resolve`, `hooks._record_native_scope`, `verify_gate` |

## Confidence

About 85%. The behaviour is fully specified and testable locally. The main uncertainty is
external: whether Claude Code 2.1.317 honours `onFailure` on hook handlers and whether the
installed Codex accepts a per-hook timeout. Both are checked first in the plan; if either is
unsupported the plan falls back to the hook's own fail-closed exit code and documents it.
