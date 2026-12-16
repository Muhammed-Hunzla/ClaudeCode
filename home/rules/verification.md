# Verification — "done" means verified

Never report done without checkable evidence (tests, build, a real run, browser check, screenshot). Full ladder: the `verify-loop` skill.

- **Loop until green:** static (build, typecheck, lint) → automated tests (acceptance criteria become tests; add tests for new behavior) → run the real path headlessly → any web UI in Playwright at phone width (375 px) and desktop width, with screenshot/console/network proof. Cover every acceptance criterion and edge case. Scale depth to the change.
- **On a failure or missing functionality:** fix or build it and re-run. Escalate only for a real scope/design decision or a fix far beyond the task.
- **Verify gate (hook-enforced):** when source changed, Stop runs the project check (`project-context verify-command`) and sends you back on failure (at most 3 times). Never weaken tests: removing tests or assertions or adding skip/xfail/only needs its own `TEST-CHANGE: <reason>` line. If the task truly cannot be finished, write `BLOCKED: <reason>`.
- **UI changes are never "small edits":** a screen-file change always gets the phone and desktop browser check (the design gate enforces it; `premium-design.md`).
- Do the reuse completion check in `reusability.md` before reporting.
- **Honest report:** say done only when done and verified. End substantial work with these headings (omit empty ones): **Done** · **Proof** (commands run, results, screenshots) · **Not verified** (what failed, was skipped or is unverified; never claim a browser check without a browser) · **Needs you** · **Next**.
