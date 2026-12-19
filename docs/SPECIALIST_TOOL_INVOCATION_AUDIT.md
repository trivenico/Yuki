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

## Authenticated audit operations API

The hosted web runtime injects the specialist audit store into the authenticated
ASGI composition. Readers with `agents:read` or `agents:manage` can inspect
bounded paginated events, filter by agent or correlation ID, inspect capacity,
verify the hash chain, and query reliability metrics and daily trends. All
routes are read-only and return no-store JSON.

Terminal invocation events include bounded duration measurements. Authorization
denials are counted separately from provider/tool failures. Reliability reports
use exact event counts and bounded latency samples; daily trend signals are
suppressed below a minimum terminal-event sample size. These metrics are
operational signals, not model-quality scores or proof of task correctness.

The web UI's specialist operations panel consumes these read-only endpoints.
The audit ledger remains a local SQLite hash chain: tamper-evident, not
immutable against an attacker who can rewrite the whole database.
