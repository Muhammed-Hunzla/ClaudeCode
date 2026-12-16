# Secrets & credentials

- **Never ask the user to paste a secret into chat, and never paste one yourself.** If a secret is exposed (chat, log, commit), tell the user to rotate/revoke it now.
- Secrets live in a gitignored, `chmod 600` `.env` at the project root; a committed `.env.example` lists the names with placeholders. Check only that a **name** exists (`grep -q '^NAME=' .env`); if present, use it and never re-ask; if missing, ask the user to add it themselves and add the name to `.env.example`.
- Pass values by reference (`$NAME`, `process.env.NAME`); never read, print or echo them (no `cat .env`, `echo $KEY`, `env`, `printenv`). If a task truly needs the literal value, say so first and take the minimum.
- Never put a secret in code, commits, PRs or logs; never `git add` a secret file; key files like `.mcp.json` stay gitignored.
- **Hook-enforced:** the tool guard blocks secret-looking writes, `.env` edits and value-revealing commands. If it blocks you, don't work around it — ask the user to run the step. Details: the `secrets-handling` skill.
