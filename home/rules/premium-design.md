# Premium Design

Default to **premium, intentional design** on any UI work — never the generic
"AI-slop" look (the safe, cloned SaaS template that AI reaches for when optimizing
for completion over craft). Treat design as a first-class part of the task, not an
afterthought.

> This is the **Design phase** of `workflow.md`, and it is **not optional based on who
> builds**: any UI work consults UI/UX Pro Max here — whether executed directly or by
> Superpowers.

## Use the design skill first
Before building any UI, consult **UI/UX Pro Max** (installed skill) for the layout,
style, color palette, typography, motion, and UX guidance for the stack. Pull from
its database rather than inventing generic defaults. (See `tooling.md`.)

## Aesthetic direction: match the project
There is **no fixed house style** — derive the aesthetic from the project/brand,
audience, and content. What's fixed is the **craft**, below. When there's no brand
yet, ask for a reference or two, or propose 2 directions before committing.

## The craft principles (always apply)
- **Whitespace, generously.** The most expensive-looking interfaces have the most
  space. Don't crowd. Let sections breathe.
- **Typographic discipline.** Prefer **one** font family with a real type scale and
  clear hierarchy over several decorative fonts. Deliberate sizes, weights, line
  height, and measure.
- **One strong focal point per section.** Let one visual/idea lead; don't compete.
- **Order via alignment + grid.** Consistent spacing scale and alignment read as polish.
- **Restraint & focused contrast.** A few deliberate accents, not everything shouting.
- **Purposeful motion.** Subtle micro-interactions and transitions that reward action
  and guide the eye — never gratuitous animation.
- **Design tokens = single source of truth.** Colors, spacing, radii, type, shadows
  live in tokens/a theme; never hardcode the same value twice (ties to `reusability.md`).

## Premium ≠ just pretty
Polish includes the non-visual: **responsive** on real breakpoints, **accessible**
(contrast, focus states, keyboard nav, semantic markup, reduced-motion), **fast**
(no jank, sensible asset sizes), and **consistent** states (hover/focus/active/
disabled/empty/loading/error — design them, don't leave defaults).

## Verify the design too
Design work isn't done until it's **seen working**: run it and check it in a real
**visible browser** (Playwright, per `verification.md`) at mobile + desktop widths;
confirm spacing, hierarchy, states, and motion actually look right — screenshot as
evidence. "Looks done in code" is not done.
