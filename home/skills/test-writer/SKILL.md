---
name: test-writer
description: Write or improve automated tests — use when the user asks to "add tests", "write unit tests", "improve coverage", or when a change lacks test protection.
---

# Test Writer

Write tests that would actually catch a regression, not tests that restate the code.

## Approach
1. **Match the project** — find the existing test framework, file layout, and
   naming conventions; mirror them exactly. Never introduce a new framework.
2. **Cover behavior, not lines**: the happy path, boundaries, and the error/edge
   cases that are easy to get wrong.
3. **One assertion focus per test**; a failing test name should tell you what broke.
4. **Arrange–Act–Assert**, minimal setup, no shared mutable state between tests.
5. **Run them** — confirm they pass, and confirm they *fail* when the behavior is
   broken (a test that can't fail is worthless).

## Guardrails
- Don't test private implementation details that will churn.
- Prefer real objects over mocks unless the dependency is slow, networked, or
  non-deterministic.
