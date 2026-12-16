---
name: ui-ux-pro-max
description: Premium design craft checklist plus the installed UI/UX Pro Max design database. Use for ANY UI work in either client, whoever builds it (including Superpowers) — building, restyling or reviewing pages, components, layouts, palettes, typography, motion, accessibility or design tokens.
---

# Premium design craft (Design phase of `workflow.md`)

The standard, the design receipt and the visual proof live in the always-loaded rule `premium-design.md`. This is the craft checklist; pull layout, style, palette, typography, motion and UX for the stack from the database (below) instead of generic defaults.

- **Match the project:** derive the aesthetic from brand, audience and content. No brand yet: ask for one or two references or propose two directions before committing.
- **Craft:** generous whitespace; one font family with a real type scale and clear hierarchy; one focal point per section; consistent grid, alignment and spacing scale; a few deliberate accents; subtle purposeful motion; design tokens as the single source for colors, spacing, radii, type and shadows.
- **Premium ≠ just pretty:** responsive at real breakpoints; accessible (contrast, focus states, keyboard, semantic markup, reduced motion); fast; every state designed (hover/focus/active/disabled/empty/loading/error).

# Running UI/UX Pro Max

Locate the repository root three parents above this skill (resolve installation symlinks first).

Use `python3 <repository-root>/scripts/external-capabilities.py ui-ux-pro-max` to obtain the installed upstream `scripts/search.py` path. Read the upstream SKILL.md two parents above that returned path. Follow its design workflow; in Codex replace `${CLAUDE_PLUGIN_ROOT}` examples with the actual resolved upstream paths rather than assuming a Claude environment variable exists.

Run the same upstream engine portably through `python3 <repository-root>/scripts/external-capabilities.py ui-ux-pro-max "<query>" --design-system`. Domain and stack queries use the upstream documented arguments. This adapter reads the original database and scripts, keeping one authoritative source. Do not persist generated design systems without the task requiring it. Missing upstream installation is an explicit blocker, never silently substitute invented guidance.
