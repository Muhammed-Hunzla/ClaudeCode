# Reusability — build once, use everywhere

The working mindset: every component, module, and value has **one home** and is
**imported** everywhere it's needed — never copy-pasted, never rebuilt. One place to
fix a bug, one place to change behavior. This is the single source of truth applied
to code. But reuse the **right** thing at the **right** time — premature reuse is
worse than duplication.

## Before building anything
1. **Search first.** Is there already a component/module/util/hook that does this
   (in this project, or an installed skill/library)? Reuse or extend it — don't
   recreate. (See `tooling.md`.)
2. If it doesn't exist and you'll clearly need it in one place, build it **local
   and simple** first. Don't abstract for reuse you can't yet see.

## When to extract into a shared unit — Rule of Three
- **1st use:** write it inline where it's needed.
- **2nd use:** duplication is allowed. Note it, but don't extract yet.
- **3rd real use:** now extract to **one shared unit** — the true shape is clear.

Extract the *same concept*, not things that merely look alike today. Two lookalikes
that will likely diverge should stay separate.

## What makes a unit reusable
- **One responsibility (SRP)** — does one thing well; one reason to change.
- **Self-contained, low coupling, high cohesion** — minimal dependencies, clear
  interface. Pass dependencies in (injection) rather than hardwiring them.
- **Composition over duplication AND over mega-abstraction** — small focused pieces
  combined, not one giant configurable everything-function.

## UI reuse
- A **component library is the single source of truth** for UI. Build the navbar,
  button, card, modal **once**; import them everywhere.
- Layer components (atoms → molecules → organisms). Keep atoms style-token-driven.
- **Design tokens** for colors, spacing, typography — never hardcode the same hex,
  size, or spacing value twice. Change the token, every component updates.

## Logic reuse
- Shared **modules/services/utilities** in a clear location (e.g. `lib/`, `services/`,
  `utils/`). Every constant, config value, and behavior lives in **one file**,
  imported by callers.
- A data-access/API client is written once and reused, not re-implemented per screen.

## The guardrail — the wrong abstraction (read this)
> Duplication is cheaper than the wrong abstraction. — Sandi Metz

If a "shared" unit is accreting a parameter, then a flag, then a conditional for each
new caller, it has become the **wrong abstraction** — confusion in a costume. The fix
is *backwards*: re-inline it into the callers, then reshape a cleaner unit from what
you now understand. **A little duplication beats a rotten shared unit.**

## Change safety
Changing a shared unit changes **every** caller. So: keep its interface stable, test
it well, and when you must change behavior for one caller, ask whether that caller
actually needs its own unit instead of a new flag on the shared one.
