---
name: project-context
description: Resolve project context, consult the main router, search recorded evidence before asking repeated questions, and record outcomes using the shared project-context engine.
---

Read the canonical `home/rules/project-context.md` relative to this skill's repository root, then use `project-context --help` for supported operations. Use the resolved project's shared engine for retrieval, evidence fetch, capture, and diagnostics. Do not invent CLI arguments. If runtime or project association is unavailable, report the gap. Hook-driven lookup and audit coverage are validated separately from this manual workflow.

For each supported active turn, follow the canonical active-assistant extraction workflow: claim one bounded batch, submit source-linked records or an explicit no-fact review, and verify the completion receipt. Unfinished work remains in the shared local queue across sessions. Never start a separate AI process for extraction.
