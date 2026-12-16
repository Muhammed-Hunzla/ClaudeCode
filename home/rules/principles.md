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
- Code maps (Understand Anything) run in auto mode in every code project: follow the session card (build once with `/understand --auto-update`, Codex: the `$understand` skill; refresh after commits; ask before `git init`). Query the code graph (`/understand-chat`, `.ua/`) before a repository-wide search; it is an index, so verify in source.
- Start a fresh session after two failed attempts at the same fix or on a task switch; update the resume note first.
