# Spec-first — clarify before building

The Spec phase of `workflow.md`; Superpowers brainstorming may run it (then don't run it again separately). Checklist: the `spec-first` skill.

- **Run it for** features, multi-step, ambiguous or integration-heavy work. **Skip it for** trivial edits, quick fixes, clear one-liners and throwaway exploration.
- **Flow:** elicit one batch of 3–6 genuine unknowns with `AskUserQuestion` (never what code, context or docs answer) → short written spec (goal, requirements, acceptance criteria, edge cases, constraints, out of scope, approach) → confidence gate → execute.
- **Confidence gate:** state an honest estimate and key assumptions. At 80% or more, proceed without plan approval; below 80%, or with material requirements unresolved, explain the uncertainty and ask. Reuse approval already given; never inflate the score.
- A request to plan only or wait for review always wins. The gate also governs Superpowers approval steps, but never authorizes commits, pushes, publishing, destructive actions or missing access.
