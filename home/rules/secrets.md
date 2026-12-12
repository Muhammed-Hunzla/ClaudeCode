# Secrets & credentials

- **Never ask the user to paste a secret into chat, and never paste one yourself.** Chat reaches the cloud, transcripts and memory. If a secret is exposed (chat, log, commit), tell the user to rotate/revoke it now.
- Secrets live in a gitignored, `chmod 600` `.env` at the project root; a committed `.env.example` lists the names with placeholders.
- Check only that a variable **name** exists (`grep -q '^NAME=' .env`, `[ -n "$NAME" ]`); if present, use it and never re-ask. If missing, ask the user to add it to `.env` themselves (give the exact name) and add it to `.env.example`.
- Pass values by reference (`$NAME`, `process.env.NAME`, `os.environ["NAME"]`); never read, print or echo them — no `cat .env`, `echo $KEY`, `env`, `printenv KEY`. If a task truly needs the literal value, say so first and take the minimum.
- Never put a secret in code, commits, PRs or logs; never `git add` a secret file.
- **Hook-enforced:** the tool guard blocks secret-looking writes, `.env` edits and value-revealing commands; Claude also denies Read on `.env*`, key files and credential dirs. If it blocks you, don't work around it — ask the user to run the step.

Storage options, memory capture and guard coverage: the `secrets-handling` skill.
