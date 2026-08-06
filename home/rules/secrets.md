# Secrets & Credentials

How to handle API keys, tokens, passwords, connection strings, and private keys so
they're stored once, reused without re-asking, and never leaked.

## Golden rule
**Never ask the user to paste a secret into the chat, and never paste one yourself.**
Anything in the conversation is sent to the cloud for inference and captured by
claude-mem/transcripts/logs. The user places secrets into the store themselves; the
tools consume them from the environment — the value should not travel through the
conversation. If a secret *does* end up in chat/history/logs, treat it as
**compromised → tell the user to rotate/revoke it.**

## Where secrets live
- A **gitignored `.env`** at the project root, `chmod 600`. The `gitignore-guard`
  hook keeps `.env`, `.env.*`, `*.pem`, `*.key`, `*.p12`, `secrets.json` out of git
  automatically (and keeps `.env.example` tracked).
- A committed **`.env.example`** lists the required variable **names** with
  placeholder values — structure shared, secrets not.
- (Higher-value keys: macOS Keychain is an option — encrypted at rest, not a file.)

## Storing once / never re-asking
- Check only for the **presence of the variable name**, never its value — e.g.
  `grep -q '^STRIPE_KEY=' .env` or `[ -n "$STRIPE_KEY" ]`.
- If the variable is present → it's configured; **use it and do not ask again.**
- If a required variable is **missing** → ask the user to add it to `.env`
  themselves, giving the **exact variable name**. Do **not** ask them to paste the
  value into the chat. Update `.env.example` with the new name + placeholder.

## Handling values — default env-reference, read only when needed
- **Default:** do not read, open, print, or echo secret values. Give tools the
  secret through the environment, not your eyes:
  - Shells: `curl -H "Authorization: Bearer $STRIPE_KEY" …` (the shell expands it;
    you never see the value).
  - Code: `process.env.STRIPE_KEY` / `os.environ["STRIPE_KEY"]`.
  - Apps/tests: inherit from the `.env`-loaded environment.
- **Exception:** if a task *genuinely* requires the literal value, you may read it —
  but **say so first**, take the minimum (e.g. check a prefix/length when debugging,
  not the whole key), and note that the value now lives in context + claude-mem.
- **Never**, under any policy: put a secret value in code, a commit, a PR, or a log;
  run `cat .env`, `echo $KEY`, `env`, or `printenv KEY` (these print values to output
  that claude-mem and transcripts capture).

## Keeping secrets out of claude-mem
claude-mem has **no native redaction** — the guarantee is behavioral and follows from
the rules above: because you don't open secret files and don't print values, the
values never enter the tool-use stream claude-mem observes. A variable **name** in a
command is fine (the shell expands the value at runtime; the value isn't in the
command text). Reading a literal value (the rare exception) **will** be captured — do
it only when necessary.

## Never commit / leak response
- Never `git add` a secret file. If you find one staged, unstage it and confirm it's
  gitignored. (Pairs with `repo-hygiene.md`.)
- If a secret was exposed (committed, pasted, logged): **rotate/revoke it now.** It
  persists in git history, backups, and logs even after deletion — rotation is the
  real fix. Optional hardening: a pre-commit secret scanner (e.g. gitleaks).
