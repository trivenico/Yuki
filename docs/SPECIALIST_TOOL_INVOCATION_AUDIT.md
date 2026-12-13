# Specialist tool invocation audit ledger

## Recorded evidence

Each manifest-authorized specialist invocation receives a UUID correlation ID.
The durable ledger records invocation start/completion/failure, authorization
allow/deny decisions, and tool execution start/completion/failure. Events include
the specialist ID, authenticated worker-service actor, tool name, required
permission, call index and bounded reason/error codes. Raw task text, tool
arguments, workspace file contents and provider prompts are deliberately omitted.

The gateway persists invocation start and authorization/execution events before
privileged reads. The underlying `AuthorizedReadOnlyTools` registry independently
performs its own audit preflight and outcome records. If the specialist ledger
cannot persist a required event, the gateway fails closed and does not start
the corresponding tool operation. A failed completion write is surfaced rather
than reported as a clean completion.

## Retention and integrity

The SQLite ledger has a configurable fixed event capacity (default 100,000,
maximum 1,000,000). It refuses further appends when full; it does not silently
delete old events or break the chain. Reads are paginated with a maximum page
size of 200 and may be filtered by agent or correlation ID. Each canonical
event is SHA-256 chained to the preceding event, and the verifier checks
sequence continuity, canonical payloads, links and hashes.

The hash chain is tamper-evident, not immutable: an attacker able to rewrite the
entire database can recompute it. Export signed checkpoints to an independently
controlled immutable store for stronger forensic guarantees. SQLite is
single-host/local-filesystem storage and is not a multi-host coordination
mechanism.

## Privacy and operations

Do not put secrets or raw user/workspace content into audit payloads. The ledger
stores metadata needed to reconstruct authorization decisions, not the data
being read. At capacity, new specialist tool calls fail closed until an
operator provisions a new audited store or performs a separately designed
verified archival procedure. Do not delete rows manually.


## Authenticated operations API

When the host injects the same audit store into `build_conversation_runtime`,
the read-only `AuthenticatedSpecialistToolAuditAPI` exposes:

- `GET /v1/specialist-tool-audit?agent_id=research&after_sequence=0&limit=100`
  for bounded history, optionally filtered by specialist or correlation ID
- `GET /v1/specialist-tool-audit/correlations/{uuid}` for one invocation trace,
  paginated with `after_sequence` and `limit`
- `GET /v1/specialist-tool-audit/integrity` for full chain verification
- `GET /v1/specialist-tool-audit/status` for entry count and remaining capacity

All routes require an authenticated session with `agents:read` or
`agents:manage`; responses are no-store. The API is read-only and does not
expose capacity mutation, row deletion, export or archival. The runtime does
not create an audit database automatically: the host provisions and injects
the same store instance used by the invocation gateway.


## Specialist audit console

The authenticated web sidebar includes a Specialist Tool Audit panel. It loads
capacity metadata after sign-in, supports manual capacity/integrity refresh,
and lets an operator filter the latest 100 events by specialist ID or
correlation UUID. Each event can open its invocation correlation trace. The
console renders all event fields with text nodes, never HTML, and exposes no
write, delete, reset or archive controls. Full chain verification is explicit
because it scans the complete ledger and can be expensive for large histories.
If the host has not injected an audit store, the panel reports the API as
unavailable without blocking the rest of the application.
