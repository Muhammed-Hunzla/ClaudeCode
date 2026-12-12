---
name: claude-mem-coexistence
description: How the Claude-Mem plugin coexists with the shared project-context engine — disabling its hooks only in enrolled projects' local settings, non-enrolled behaviour, privacy and cost notes. Use when enrolling a project, configuring plugins or answering memory data-flow questions.
---

# Claude-Mem coexistence

Claude-Mem is an existing native Claude Code plugin. Preserve its installation and
historical `~/.claude-mem` data. Its compressed summaries are recall aids, never
authoritative evidence or a replacement for code, tests, configuration, and
deliberate project documentation.

## Enrolled projects
The shared project-context engine owns capture, every-prompt retrieval, and
project-local evidence for enrolled projects in both clients. Disable overlapping
Claude-Mem plugin hooks only in the enrolled project's local settings:
`.claude/settings.local.json` sets `enabledPlugins["claude-mem@thedotmack"]` to
`false`. Keep unrelated settings and plugins unchanged. Native local settings
override project and user settings. An already running Claude session may require a
restart or supported plugin reload before previously loaded hooks stop; report that
limitation.

Use `project_context.client_config.configure_enrolled_project` for this merge; it
validates enrollment, ignores the exact local settings/backup paths before writing,
preserves prior content, and never deletes plugin data. Do not disable the plugin
globally, migrate its database automatically, or run two independent
capture/summary/injection pipelines over the same enrolled activity. Import
historical plugin data only through an explicit, tested source selection.

## Non-enrolled projects
The user's existing native integration can remain active. Verify worker health
before relying on its coverage; a registered plugin does not prove capture is
working. Do not automatically start indexing or expand its capture scope as an
incidental prerequisite to unrelated work. Native Claude memory remains a separate
client capability; do not claim its behavior is equivalent to the shared project
store.

## Privacy, authority, and cost
A local worker/database does not imply all processing stays on the machine.
Claude-Mem can use the agent SDK/model for compression, which may send content to a
configured cloud provider and consume tokens. Inspect the installed version's actual
configuration before making data-flow or retention claims. The optional
standalone-provider processor remains off. The approved active-assistant extraction
workflow (the `project-context` skill) uses the current Claude Code or Codex model
for bounded batches, not an archive-wide background provider.

Authoritative decisions belong in the project's established documentation. Curated
personal memory is a recall aid; generated summaries and graphs are derived indexes.
Verify drift-prone remembered facts against current source.

`config/post-install.sh` can initialize/start the existing worker only through the
explicit legacy `setup.sh --external-tools` stage. It is not part of default shared
enrollment or an automatic whole-codebase indexing step.

Supported local plugin settings and precedence:
https://code.claude.com/docs/en/settings-reference#enabledplugins and
https://code.claude.com/docs/en/plugins/install#choose-an-install-scope.
