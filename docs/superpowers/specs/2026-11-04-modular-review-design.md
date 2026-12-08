# Modular review evidence and dashboard acceptance

EXISTING setup. Confidence: 90%; user authorized fixing observed gaps and fresh blind tests.

Problem: the previous Claude run extracted count formatting but duplicated its callers' row-building pipeline, and did not inspect the finished implementation before reporting done. Codex passed that bounded test.

Design: strengthen the canonical reusability policy used by both clients. Require a pre-edit common-responsibility map and a post-last-edit source inspection with consumer/variant evidence. Sharing a leaf helper alone does not satisfy the common pipeline requirement. Keep completion requirements in the same canonical rule and link from verification; do not fork client policies. No generic duplicate detector will be presented as semantic enforcement.

Alternatives: repeating stronger prose alone lacks observable criteria; a generic blocking scanner cannot reliably distinguish independent lookalikes from duplicated responsibilities. Choose explicit source-backed checkpoints and fresh observed acceptance, reporting any failures rather than declaring universal compliance.

Success: both clients, in fresh sessions and without reuse words in their task prompt, inspect before editing, share dashboard header/stats/filter markup and interactions, scope a compact purple style to Instantly only, reread final source after last change, run tests/browser checks, and report reuse evidence. Parent independently verifies browser behavior/style at desktop and mobile, source ownership, and process chronology. Retain original failed evidence.

Scope: shared rules plus disposable fixtures and reports. No production dashboard changes, no commits or outward publication, no global permission bypass. Existing user rules and confidence gate remain. Tests use existing Playwright and browser binaries. Live model runs incur normal usage. Fresh sessions can fail even with improved instructions; report that honestly.

Observed first dashboard run: Claude shared complete rendering but omitted the visible pre-edit map; added an explicit @rules/reusability.md import in its existing home router to ensure canonical delivery. Codex Chromium launch was blocked by its subprocess sandbox; repeat uses the same unrestricted local execution permissions as the parent session, scoped to disposable work by prompt, without changing global settings. These conditions must be disclosed in acceptance.

Second observed run: explicit import still did not produce Claude pre-edit map. Add a short shared implementation checkpoint to the existing prompt hook before historical evidence, keeping the 2000-byte delivery cap and extraction instruction. Test delivery for both clients and repeat fresh sessions. This is automatic prompting, not a machine-verified completion gate.

Further live evidence: automatic prompt delivery still did not cause Claude to publish a pre-edit map. Add a targeted PreToolUse gate shared by both clients. It validates current-turn public map presence before recognized file mutation tools/shell patterns, not semantic correctness; retain independent source/browser review. Tests cover missing map, hidden-text exclusion, new-turn reset and read-only allowance. Unknown tools and complex shell semantics remain a stated limitation; native trust is not bypassed.

Final implementation supersedes the transcript-text prototype with a structured reuse-preflight receipt scoped to project/client/session/prompt turn and revision. Source-path and empty-new-project validation are tested. Fresh final sessions passed modular dashboard acceptance; see the work/dashboard-e2e-v7 report for prior failures, execution conditions, and limits. Semantic correctness and final review are still evidence-based policy, not a universal machine guarantee.
