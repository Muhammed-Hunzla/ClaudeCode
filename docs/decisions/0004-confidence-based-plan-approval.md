# ADR 0004: Confidence-based plan approval

Date: 2026-10-29
Status: accepted by the user

## Decision

Use the confidence gate defined in `home/rules/spec-first.md` for both clients.
The user selected automatic continuation at confidence of at least 80%, with
approval required below that threshold. Substantial work still requires a spec
and the applicable Superpowers skills. Confidence reflects understanding of the
requirements and approach; it is not a calibrated probability of correctness.

## Consequences

The assistant states its estimate and material assumptions. Explicit plan-only
requests, missing authorization, and separate Git/destructive-action rules retain
precedence. No technical approval lock was selected or implemented.

Corrected 2026-12-12: the gate still lives in `home/rules/spec-first.md`; the Superpowers
executor policy (former `home/rules/superpowers.md`) and who runs the Spec phase now live in
`home/rules/workflow.md`, per the rules refactor; the decision is unchanged.
