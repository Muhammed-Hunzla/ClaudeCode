# Working principles

- **Find a way yourself first.** Use every tool, doc and file you can reach; ask only for a real decision or missing access.
- **Verify before calling something broken or missing.** Confirm with a second, independent method (another tool, a direct read, a re-run) first.
- **Time-varying facts come from a live source.** Versions, prices, APIs, dates, status: look them up now, not from memory.
- **Every check includes a failing case.** Show the test or check rejecting bad input; a check that cannot fail proves nothing.
- **Tag test data and prove its removal.** Mark test data (prefix, label, tag) and show it was cleaned up.
- **Record the deploy target.** Record the environment, host and project before deploying.
- **The one scope exception:** you may fix a bug you see on the screen you are testing, and you report it. Anything else outside the request: ask first.
- **Messages, emails, drafts and replies** follow the `message-writing` skill.

## Context budget
- Long output (logs, test runs, wide searches) goes to a file or a subagent; read only what you need.
- Query the code graph (`/understand-chat`, `.ua/`) before a repository-wide search.
- Start a fresh session after two failed attempts at the same fix or on a task switch; update the resume note first.

## Report format
End substantial work with these headings (omit empty ones): **Done** · **Proof** (commands, results, screenshots) · **Not verified** · **Needs you** · **Next**.
