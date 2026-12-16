# 0013: Design gate (hook-enforced UI design and visual check)

Status: Accepted, 2026-12-15.

## Context

An assistant changed a UI layout on its own guess: no clarifying question, no UI/UX Pro Max,
no options, no rendered check, then it reported "done" after a type check. The design process
and the phone/desktop browser check were text-only rules (and since the rules refactor the
design standard lived only in an on-demand skill). Nothing enforced them. The user approved
making them enforced in both Claude Code and Codex, like the reuse gate (ADR 0006) and the
verify gate (ADR 0007).

## Decision

- **Screen files** are `.tsx .jsx .vue .svelte .astro .html .css .scss .sass .less` and
  `tailwind.config.*` / `postcss.config.*`, except under `node_modules`, `dist`, `build`,
  `.next`, `coverage`, `__tests__`, `tests`, `test`, `.project-memory`, `.superpowers`, and
  `*.test.*`, `*.spec.*`, `*.stories.*` (one function, `design_gate.is_screen_file`).
- **Design receipt (PreToolUse).** After the reuse gate, a write aimed at a screen file inside
  a registered project needs a design receipt for the project that owns the file (decided from
  the file's path alone, `Identity.owner_of`, so a chat in project A writing into project B
  needs B's receipt), this client and session. A screen file outside every registered project
  stays allowed. The denial tells the assistant to consult the `ui-ux-pro-max` skill, ask the
  user (show 2-3 options, or ask them to confirm the exact design), end its turn, and after the
  user replies run `project-context design-preflight <project> '<json>'` with
  `design_reference` and a `decision` (`user_choice` with options/chosen, or `user_spec`) that
  quotes the reply. The first allowed write after a receipt echoes the recorded decision and
  quote in one `systemMessage` line, so the transcript shows what was claimed.
- **Shell writes.** Only operands of known writers count as written paths (`shell_writes`):
  redirect targets, `sed -i`/`perl -i` files, `tee`, `touch`, `rm`, `truncate`, `cp`/`mv`/`ln`/
  `rsync`/`install` destinations, `dd of=`, operands of `--write`/`--fix`/`-w` formatters
  (`prettier`, `eslint`, `stylelint`, `gofmt` ...), the files a patch names for `git apply` or
  `patch`, and paths in interpreter `-c`/`-e` code that opens a file for writing. A screen file
  that a command only reads (`grep`, `cat` as input, a script argument, a commit message) does
  not trigger the gate. The same module decides which shell commands may write at all, for both
  gates (the reuse gate also asks for a receipt before `git apply`, `patch`, `ln`, `dd`,
  `rsync`, `install`, `truncate` and formatter `--write`/`--fix` runs).
- **Anti-fabrication.** The quote (3+ words, whitespace normalised; for `user_choice` also the
  user's whole reply when it is shorter, such as "B") must appear in a prompt the user typed in
  this session after the design gate first blocked it in that project (the block time is kept
  per project and session; a Stop-time design send-back counts as a block). This forces a real
  round trip: the user's original request cannot be quoted. A `user_choice` quote must also
  name the chosen option: its text (case and spacing ignored) or, when every option is
  labelled (`A) ...`, `2. ...`), its label (`B`, `option B`, `B)`; a lone `A` or `I` is read as
  an English word). Only prompts captured by the prompt hook count: the hook marks each
  prompt's stored body with its arrival time (a hash in the project store), so prompts recorded
  through the MCP/CLI `prepare`/`record` paths, which an agent can call, are not trusted. The
  marks are looked up in the receipt's project and in the projects the session is bound to or
  moved from. `<agent-message>` hand-backs and `<task-notification>` text are removed before
  matching. Corrected 2026-12-15: before review I1 any 3 words of any prompt in the session
  were accepted, so a quote of the original request passed.
- **Session scope.** The receipt lasts for the rest of the session. A subagent may record its
  own (keyed like reuse receipts, by `agent_id`) and otherwise inherits its parent session's
  receipt: the user's choice covers the work the parent delegates, as a current reuse receipt
  of the session covers its subagents. Projectless chats and non-screen writes are unaffected.
- **Design check at Stop.** A turn whose changed paths include screen files, in a session with
  no design receipt for the project (its own or a subagent's), is sent back with the
  design-receipt steps and told to end its turn with `BLOCKED: waiting for the user's design
  choice` while it waits. Only `BLOCKED:` waives a missing design receipt; `NOT CHECKED
  VISUALLY:` does not. This catches shell writes the PreToolUse scan could not place.
- **Visual proof (Stop).** After the verify gate, on its snapshot and changed paths: a turn that
  changed screen files needs a `project-context visual-proof <project> '<json>'` receipt
  recorded after the last screen change (the later of the last allowed screen write and the
  newest changed screen file's mtime), a `NOT CHECKED VISUALLY: <reason>` line or a `BLOCKED:`
  line. Screen writes this turn made into another registered project (allowed by that
  project's design receipt) also need that project's visual proof, recorded after its last
  allowed screen write. Otherwise the assistant is sent back (verify continuation prefix); the
  design and visual send-backs share one cap of 3 per turn.
  Screenshots need a phone width (<= 430) and a desktop width (>= 1024), must exist, be PNG,
  JPEG or WebP by magic bytes, exceed 1 KB, be newer than the last screen change, be distinct,
  and a PNG's pixel width must be 1-4 times its declared CSS width.
- **Shared pipeline.** Write detection, write targets, project resolution, receipt keys and the
  block command moved from `reuse_gate.py` to `receipts.py`; both gates use it. Agents may run
  both commands (they are space-scoped, not admin): the quote check is the safeguard.
- `premium-design.md` is an always-loaded rule again (780 bytes); the craft checklist stays in
  the `ui-ux-pro-max` skill.

## Consequences

UI work in a new session starts with a question to the user and a reply; even a user who gave
the exact design up front is asked to confirm it, and that reply is quoted with `user_spec`.
Every UI turn costs a screenshot pass or an explicit statement that it was not checked. The
gate proves a choice and screenshots were recorded, not that the design is good or that the
screenshots show the changed page. Shell edits the PreToolUse scan cannot place (for example a
script that writes a `.css` file) are caught at Stop by the changed paths, both for the design
receipt and for the visual proof, not before the write; this holds only for the project the
turn runs in (a shell edit into another project is not seen at Stop). A screen file deleted by a shell command has no mtime; only a recorded write
time counts for it. Long prompts are stored capped (head and tail), so a quote from the omitted
middle is not found.
