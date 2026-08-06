---
name: explain-code
description: Explain how a piece of code, file, or system works — use when the user says "explain this", "walk me through", "how does this work", or wants an architecture overview of unfamiliar code.
---

# Explain Code

Produce a clear, layered explanation of the target code.

## Approach
1. **Locate** the entry point and the target's boundaries (what calls it, what it calls).
2. **Summarize top-down**: one sentence on what it does overall, before any detail.
3. **Trace the main path**: the happy-path flow, step by step, referencing
   `file:line` so the reader can click through.
4. **Call out** non-obvious parts: side effects, error handling, invariants, gotchas.
5. **Stop when the reader could modify it safely** — don't narrate every line.

## Style
- Lead with the conclusion, then support it.
- Use the code's own vocabulary; define domain terms once.
- Diagram only when control flow is genuinely hard to follow in prose.
