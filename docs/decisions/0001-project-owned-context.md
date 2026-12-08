# ADR 0001: Project-owned context shared by coding clients

Status: accepted for implementation by the user, 2026-10-28.

Each enrolled project owns a gitignored `.project-memory/` directory. SQLite is the
canonical evidence/knowledge store. The global registry contains project paths,
identifiers and session bindings, never a pooled archive. Claude Code and Codex
use one Python engine through native lifecycle adapters, a CLI and a local MCP
server. Every UserPromptSubmit performs a fresh lookup and emits an audit receipt
or an explicit unavailable/unresolved result; tool switching requires no handoff.

Navigation and graph separation are specified in [ADR 0002](0002-context-router-and-map.md).

Capture, redaction, indexing, routing and lookup require no model. Relevant bounded
excerpts may reach the active coding assistant. Optional provider extraction is
disabled until an explicitly selected provider and budget are configured; inferred
records remain proposed. There is no default paid SDK call or assumption that a
coding subscription supplies an API key.

Only project-selected external scopes or supplied exports are imported. A generic
connector contract supports cursors, edits and retained tombstones. Actual platform
adapters require connection and capability verification. Remote deletion/disconnect
does not delete the authorized local archive.

Ordinary Claude chats, Cursor, Grok, v0 and on-device models are outside this release.
Native client trust, prompt event delivery and access to visible transcripts remain
host responsibilities. Unsupported paths must be reported, not called automatic.
