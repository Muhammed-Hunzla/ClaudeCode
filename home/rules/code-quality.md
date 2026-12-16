# Code Quality

## Must
- Change only what was asked. Never remove code, files, settings or content outside the task; never revert an earlier deliberate change — if it looks wrong, ask.
- Never delete permanently: move unwanted files to the project's git-ignored `_to_delete/` (the command guard blocks `rm -r` outside build/cache dirs, `git reset --hard`, `git clean -f`, force-pushes).
- Validate and sanitize anything crossing a trust boundary (user input, network).

## Single source of truth
- Every fact, constant or config value lives in exactly one place; import or reference it. Same logic twice: extract it (`reusability.md`); don't abstract mere look-alikes.
- **Conflict procedure:** when two files disagree, find the authoritative source (code, tests, config, then the owning doc), fix the copy to match it, and add a dated correction note (`Corrected YYYY-MM-DD: … per <source>`; in a changelog, a new line naming the earlier date).

## Readability
- Names say what a thing is or does (no non-standard abbreviations); match the surrounding file's style, comment density and idioms; clarity over cleverness.
