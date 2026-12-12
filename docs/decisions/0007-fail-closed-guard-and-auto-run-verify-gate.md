# 0007: Fail-closed tool guard and auto-run verify gate

Status: Accepted, 2026-12-09.

Phase A adds two enforcement layers to the shared hooks. Unlike the reuse checkpoint (ADR 0006), the PreToolUse secret and command guards are meant to stop real damage. They run in every folder before project resolution, in both clients. Any internal error denies the call, and the Claude handler is installed with `onFailure: block`. When the context store fails, the reuse checkpoint still allows the tool, but the guards still run and deny. The guards parse shell text on a best-effort basis. Commands built at run time and wrapper arguments can bypass them, so they reduce accidents and do not form a sandbox.

The Stop-time verify gate runs the project's check when a turn changed source files. The check is the command saved with `project-context verify-command`, or one auto-detected from `package.json`, pytest config, `Makefile`, `Cargo.toml` or `go.mod`. Every git working tree the user opens is auto-registered, so the gate covers every repository. The hook process runs the command itself. That means no client permission prompt, and the command runs outside the Codex sandbox. An untrusted clone's `conftest.py` or `scripts.test` therefore runs after the first source edit. A command given to `verify-command` is a quoted argument, so the command guard never sees it, and it runs at every later Stop. We accept this because the user chose auto-detection, so that verification happens without setup. The risk is recorded in `docs/KNOWN_ISSUES.md` and described in `docs/PROJECT_CONTEXT.md` (Verification gate).

The check is capped at 300 seconds (`STOP_BUDGET_SECONDS`) for every client, inside the installer's 360-second Stop timeout. A larger `--timeout` or a blank command is rejected. The check runs in its own process group, and a timeout kills the whole tree. Its output is decoded and redacted before it reaches the proof file. Verify-gate errors never block a turn; they appear as a visible message.

Because the package is an editable install, a broken edit to the guard source denies every tool call, including the edits that would fix it. Guard code is changed in a separate copy and swapped in only after its checks pass.

Follow-ups: run `command_guard.check_command` on the text given to `verify-command`, and consider requiring an explicit `verify-command` in repositories the user never enrolled on purpose.
