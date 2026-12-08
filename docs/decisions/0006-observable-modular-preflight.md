# 0006: Recorded modular preflight for detected writes

Status: accepted for the user-authorized workflow, 2026-11-04.

Repeated fresh Claude sessions produced shared code and final inspections but omitted the required pre-edit map despite instructions. A prototype requiring public transcript text denied writes but stalled Claude: intermediate narration was not reliably observable. That prototype was rejected; no hidden reasoning was read to compensate.

Both native clients now route PreToolUse through one `reuse_gate.py`. Recognized file-writing tools and conservative shell mutation patterns require a structured `project-context reuse-preflight` receipt. The active assistant records common responsibilities, shared units, consumers, intended differences, and inspected source paths. The CLI validates bounded fields and in-project files, then saves the receipt in the project's ignored SQLite sync_state. An empty new project has an explicit validated exception. The gate matches project, client, session, and native prompt turn/revision; it does not depend on intermediate text visibility. Read-only tools and recording the receipt stay available. Native trust is not synthesized.

Receipt presence is an observable checkpoint, not proof that an architecture is correct. This is not an exhaustive shell security parser and does not cover every external mutation tool. The canonical `home/rules/reusability.md` still requires final source/consumer review, tests and style-isolation checks. Live acceptance must inspect those independently.

The existing UserPromptSubmit path also supplies a short checkpoint within its 2,000-byte cap. Redundant metadata is dropped before evidence; canonical retrieval audits retain the routing metadata. Fresh-evidence regression tests protect delivery.
