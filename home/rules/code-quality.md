# Code Quality

## Must
- Change only what was asked. Never remove code, files, settings or content outside the task; never revert an earlier deliberate change — if it looks wrong, ask.
- Never delete permanently: move unwanted files to the project's git-ignored `_to_delete/`. The command guard blocks `rm -r` (build/cache dirs excepted), `git reset --hard`, `git clean -f` and force-pushes; plain `rm file` is not blocked.
- Never hardcode or commit secrets, keys or tokens; read them from env or an ignored config file (`secrets.md`). Key files like `.mcp.json` belong in `.gitignore`.
- Validate and sanitize anything crossing a trust boundary (user input, network).
- Before calling code done, build, test and lint by running them (`verification.md`). Say plainly if a step was skipped or failed; never report success you didn't verify.

## Single source of truth
- Every fact, constant or config value lives in exactly one place; import or reference it. Duplication guarantees drift.
- The same logic in two places: extract it (`reusability.md`). Don't abstract things that merely look alike.
- **Conflict procedure:** when two files disagree, find the authoritative source (code, tests, config, then the owning doc), fix the copy to match it, and add a dated correction note beside the fix (`Corrected YYYY-MM-DD: … per <source>`; in a changelog, a new line naming the earlier date).

## Readability
- Names say what a thing is or does; no abbreviations that aren't domain-standard.
- Match the surrounding file's style, comment density and idioms.
- Prefer clarity over cleverness; the next reader is an AI or a tired human.
