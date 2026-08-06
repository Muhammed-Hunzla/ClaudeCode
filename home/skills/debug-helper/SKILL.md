---
name: debug-helper
description: Systematically diagnose a bug, error message, crash, or unexpected behavior — use when the user reports something broken, pastes a stack trace, or says "why isn't this working".
---

# Debug Helper

Diagnose before fixing. Resist the urge to guess-patch.

## Method
1. **Reproduce** — establish the exact inputs/state that trigger it. If you can't
   reproduce, say so and gather what you'd need.
2. **Read the error literally** — the message and top stack frame usually name the
   file and line. Start there, not at a hypothesis.
3. **Form one hypothesis** about the root cause; state it.
4. **Test it** — add a log, inspect a value, or write a failing test that isolates it.
5. **Fix the cause, not the symptom** — a fix that only suppresses the message is
   not a fix. Explain the causal chain in one or two sentences.
6. **Verify** — re-run the repro and the test suite. Report the actual result.

## Guardrails
- Change the minimum needed. Don't refactor while debugging.
- If the root cause is uncertain, say what's confirmed vs. still suspected.
