# Verification — "done" means verified, not written

> This is the **Verify + Report phases** of `workflow.md`. It applies whoever
> executed the build — directly or via Superpowers' TDD/review.

**"Looks done" is a weak signal.** Never report a task done until it is proven done
with **externally-checkable evidence** — tests, a build, runtime behavior, a browser
assertion, a screenshot — not narrative "this looks right." This is the last phase of
every substantial task, after implement (pairs with `spec-first`).

## The verify → fix loop (run until green)
After implementing, run the checks that apply, then **fix and re-run until they pass**.
Do not stop at "it compiles."

1. **Static** — build, typecheck, lint. Zero errors.
2. **Automated tests (headless)** — run the suite. For new behavior, add tests; the
   **acceptance criteria from `spec-first` become the tests** (a test written to the
   criterion is a "done" you can't fake).
3. **Runtime (headless)** — actually run the app / CLI / server and exercise the real
   path. Observe behavior, not just an exit code.
4. **Browser (any web UI)** — drive it in a real browser via **Playwright** (MCP/CLI):
   navigate, click, fill, assert the UI actually works. Headless for automated E2E;
   headed to observe. Capture proof (screenshot, console, network). Say so if
   Playwright/browser isn't available — don't claim a UI was verified when it wasn't.

Verify against **every acceptance criterion + the edge cases** (`spec-first`), not
just the happy path.

## Modular-development completion gate
Follow the pre-completion reuse check in `reusability.md` before reporting done.
The gate requires actual source inspection after the last edit, including new
untracked files; tests or git status alone are insufficient.
Include shared units, affected consumers, verification evidence and justified
exceptions in the completion report. Passing a build alone does not prove reuse.

## When a problem is found
If any check fails, or you find an **error, an issue, or missing functionality**:
- **Fix it / build it, then re-run the loop.** Keep going until green.
- **Escalate only for a real decision:** if the fix needs a scope/design choice, or
  balloons well beyond the task, pause and ask — don't silently make a big call.
- Don't hand back a half-working result and call it done.

## Honest reporting (the point)
- Say "done" **only** when it's actually done **and** verified.
- Report **what you tested and the evidence**: the commands run, tests passing, what
  you observed on screen / the screenshot. Proof, not a vibe.
- If something genuinely couldn't be verified (needs prod creds, an external service,
  a device you don't have), **state that plainly** — never imply it was verified.
- Never claim a success you didn't observe. If a step was skipped or a test failed,
  say so with the output.

## Scope it (deliberate)
Match verification depth to the change: a typo/one-liner needs a build + run-the-
affected-path check; a feature or UI change needs the full ladder including browser.
Prefer externally-checkable signals over self-review at every level.

## Tools
Use the installed `verify` and `run` skills, Playwright (MCP/CLI) for driving/asserting
the UI, and Superpowers' TDD/finish phase where it fits. When a page is slow, janky, or
failing for an unclear reason, use **Chrome DevTools MCP** to measure it (performance /
Web Vitals / Lighthouse) and inspect console + network — that's the "why", which a
Playwright screenshot can't give (see `tooling.md`).
