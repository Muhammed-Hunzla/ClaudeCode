# Modular Review Implementation Plan

**Goal:** close observed partial reuse and missing final inspection gaps in both clients and test dashboard styling in fresh sessions.
**Architecture:** one canonical rule, both existing client routers; isolated dashboard fixtures and source/browser evidence.
**Tech stack:** Markdown rules, Python CLI harness, vanilla JavaScript, Playwright.
**Constraints:** no commits, no production dashboard edits, no prompt-level modularity reminders; preserve previous evidence.

- [x] Strengthen `home/rules/reusability.md`: pre-edit responsibility map, whole common pipeline, final source read after edits, explicit consumer/variant evidence. Link checkpoint in `home/rules/verification.md`.
- [x] Install with `python3 scripts/install-environment.py`; verify both bindings and run `python3 -m unittest discover -s tests -q` plus `git diff --check`.
- [x] Prepare two identical fresh dashboards with Aimfox header/stats/status filter; ask each client to add Instantly with distinct data and compact purple stats, preserving Aimfox. Use normal global rules and no model override.
- [x] Inspect ordered tool evidence and final source. Independently run browser assertions for navigation, filtering, empty state, data, desktop/mobile geometry and scoped styles; save screenshots.
- [x] Write a truthful report with pass/fail per checkpoint, commands and limits. Keep failures visible; do not weaken acceptance to pass.

- [x] Replace unreliable narrative-only preflight with a validated, project/session/turn-scoped `reuse-preflight` CLI receipt and shared native PreToolUse guard; regression-test existing and empty new projects.

Final acceptance evidence: `work/dashboard-e2e-v7/REPORT.md` in the local Codex workspace (not part of this repository). Earlier failed iterations are retained and disclosed there. No commits were made.
