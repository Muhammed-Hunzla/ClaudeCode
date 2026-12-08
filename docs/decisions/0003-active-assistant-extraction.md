# ADR 0003: Extract context with the active coding assistant

Date: 2026-10-29
Status: accepted

## Decision

Claude Code and Codex use their active assistant to turn bounded source evidence
into structured project knowledge. Both call the same local claim/complete
interface. No second model process, separate provider key, or on-machine model is
required. This amends ADR 0001's default extraction policy; the optional standalone
provider remains disabled.

The local engine owns evidence chunking, leases, validation, transactions and
completion receipts. The assistant owns semantic interpretation. An extraction
receipt is committed only with its records and exact reviewed-chunk coverage;
empty records explicitly represent a no-fact review. Verbatim source quotes and
project-local IDs establish provenance. Interpretations remain proposed.

Every supported prompt still retrieves context. Each active turn performs a
bounded extraction pass, sharing capacity between current-session evidence and
historical backlog. A one-time native Stop continuation can request a missing pass.
It never invokes another AI itself. Failed or interrupted work remains pending;
expired leases make it available to a later session, including the other client.
The final assistant response captured at Stop is eligible on the next active turn.

## Consequences

Extraction consumes the active assistant's normal usage allowance and time.
It cannot run while all assistants are closed, and a large archive takes multiple
passes. Local storage does not mean local model processing: bounded source batches
are sent to the active coding assistant, as explicitly approved by the user.
Native hook trust, tool permissions and tool availability still apply. Missing
receipts are reported as pending rather than claimed as successful extraction.

The database remains canonical. Router pages and the separate Understand Anything
context graph are derived indexes refreshed through the existing publication path.
