# Specialist tool invocation audit ledger

## Recorded evidence

Each manifest-authorized specialist handler invocation receives a UUID correlation
ID. The durable ledger records invocation start/completion/failure, authorization
allow/deny decisions, and tool execution start/completion/failure. Events include
the specialist ID, authenticated worker-service actor, tool name, required
permission, call index, and bounded reason/error codes. Raw task text, tool
arguments, workspace file contents, and provider prompts are deliberately omitted.

The gateway writes an authorization decision and execution-start event before
calling the underlying tool registry. The existing registry independently
writes its own audit preflight and outcome records. If the specialist ledger
cannot persist a required event, the gateway fails closed and does not start
the corresponding tool operation. A failed completion write is surfaced to
the caller rather than reported as a clean completion.

## Retention and integrity

The SQLite ledger has a configurable fixed event capacity (default 100,000,
maximum 1,000,000). It refuses further appends when full; it does not silently
delete old events or break the chain. Reads are paginated with a maximum page
size of 200. Each canonical event is SHA-256 chained to the preceding event,
and the verifier checks sequence continuity, canonical payloads, links, and
hashes.

The hash chain is tamper-evident, not immutable: an attacker able to rewrite the
entire database can recompute it. Export signed checkpoints to an independently
controlled immutable store for stronger forensic guarantees. SQLite is
single-host/local-filesystem storage and is not a multi-host coordination
mechanism.

## Privacy and operational limits

Do not put secrets or raw user/workspace content into audit payloads. The ledger
stores metadata needed to reconstruct authorization decisions, not the data
being read. At capacity, new specialist tool calls fail closed until an
operator provisions a new audited store or performs a separately designed
verified archival procedure. Do not delete rows manually.


## Authenticated operations API

When `specialist_tool_audit_store` is explicitly injected into `build_conversation_runtime`, the read-only `AuthenticatedSpecialistToolAuditAPI` exposes `GET /v1/specialist-tool-audit` with optional `agent_id`, `correlation_id`, `after_sequence` and `limit` filters; `GET /v1/specialist-tool-audit/correlations/{uuid}` for one bounded invocation trace; `GET /v1/specialist-tool-audit/integrity` for a full chain verification; and `GET /v1/specialist-tool-audit/status` for capacity. All routes require an authenticated session with `agents:read` or `agents:manage`, reject duplicate query parameters and duplicate authorization headers, and return `Cache-Control: no-store`. The API is read-only and exposes no delete, reset, export or capacity mutation operation. The host must inject the same store instance into both the invocation gateway and API runtime; no implicit database is created.


## Web operations console

The authenticated web workspace includes a compact Specialist Tool Audit panel. After sign-in, users with `agents:read` see audit capacity; they can explicitly request bounded history filtered by specialist ID or correlation UUID and open an invocation trace. Full hash-chain verification is an explicit operator action because it scans the complete ledger and may take time as the ledger grows. The UI creates event elements with DOM APIs and writes all audit values through `textContent`; it does not render event payloads as HTML. The panel is read-only and does not poll automatically.
