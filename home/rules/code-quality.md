# Code Quality

Baseline standards for any code written or changed.

## Single source of truth
- Every fact, constant, or config value lives in exactly one place. Never duplicate
  it — import or reference it. Duplication guarantees drift.
- If you find the same logic in two places, extract it before adding a third.

## Naming & readability
- Names say what a thing is or does; no abbreviations that aren't domain-standard.
- New code reads like the code around it — match the file's existing style,
  comment density, and idioms rather than importing your own.
- Prefer clarity over cleverness. The next reader is an AI or a tired human.

## DRY, but not premature
- Remove real duplication; don't abstract two things that merely look alike today.
- Full discipline — when to extract, component/module reuse, the wrong-abstraction
  guardrail — lives in `reusability.md`. Follow it for anything reuse-related.

## Security baseline
- Never hardcode secrets, keys, or tokens. Read from env or an ignored config file.
- Never commit a file containing a real credential. `.mcp.json`-style key files
  belong in `.gitignore`.
- Validate and sanitize anything crossing a trust boundary (user input, network).

## Before calling code done
- It builds, tests pass, linter is clean — and you have *run* them, not assumed.
- If a step was skipped or a test failed, say so plainly. Never report success you
  didn't verify.
- Full discipline — the verify→fix loop, headless + browser testing, and honest
  reporting — lives in `verification.md`. "Done" means verified, not written.
