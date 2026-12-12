# Claude-Mem coexistence

- Keep the Claude-Mem plugin and its `~/.claude-mem` data. Its summaries are recall aids, never authoritative over code, tests, config and project docs; verify drift-prone facts in source.
- **Enrolled projects:** project-context owns capture and retrieval. Disable Claude-Mem hooks only in that project's `.claude/settings.local.json` (`enabledPlugins["claude-mem@thedotmack"] = false`) via `project_context.client_config.configure_enrolled_project`. Never disable it globally, migrate its database automatically, or run two capture pipelines over the same activity; a running session may need a restart.
- **Other projects:** it may stay active; verify worker health before relying on it; don't start indexing as a side effect.
- A local worker doesn't mean local-only processing: inspect its configuration before claiming data flow or retention.

Procedure, privacy and settings references: the `claude-mem-coexistence` skill.
