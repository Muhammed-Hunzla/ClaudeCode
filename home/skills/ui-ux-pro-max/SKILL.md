---
name: ui-ux-pro-max
description: Use the installed upstream UI/UX Pro Max searchable design database for layout, palette, typography, accessibility, motion and UI reviews in either coding client.
---

Read canonical `../../rules/premium-design.md` relative to this skill directory. Locate the repository root three parents above this skill (resolve installation symlinks first).

Use `python3 <repository-root>/scripts/external-capabilities.py ui-ux-pro-max` to obtain the installed upstream `scripts/search.py` path. Read the upstream SKILL.md two parents above that returned path. Follow its design workflow; in Codex replace `${CLAUDE_PLUGIN_ROOT}` examples with the actual resolved upstream paths rather than assuming a Claude environment variable exists.

Run the same upstream engine portably through `python3 <repository-root>/scripts/external-capabilities.py ui-ux-pro-max "<query>" --design-system`. Domain and stack queries use the upstream documented arguments. This adapter reads the original database and scripts, keeping one authoritative source. Do not persist generated design systems without the task requiring it. Missing upstream installation is an explicit blocker, never silently substitute invented guidance.
