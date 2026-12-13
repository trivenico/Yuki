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


## Reliability metrics and trends

The read-only operations API exposes `GET /v1/specialist-tool-audit/metrics?window_seconds=86400&sample_limit=5000` and `GET /v1/specialist-tool-audit/trends?days=7&minimum_terminal_events=5`. These endpoints use the same `agents:read` / `agents:manage` permission gate. Counts are exact over the selected UTC time window, with a hard maximum of 200 distinct specialist IDs per aggregation to bound response size. Latency summaries use only the newest bounded terminal-event sample and report sample counts/truncation; historical events without duration are not guessed. Manifest-authorized invocation completion/failure events record monotonic elapsed milliseconds as bounded integer metadata; task text, tool arguments, workspace contents and prompts remain excluded.

Daily signals are conservative indicators, not an automated diagnosis or action trigger: fewer than the configured minimum terminal events is `insufficient_data`; failure/denial rates at or above 20% are `degradation`; rates at or above 50% are `severe_degradation`. Denials count as unsuccessful terminal outcomes. Metrics do not start, stop, route or revoke specialists. Operators should inspect correlation traces before taking action. Trend aggregation is exact for the configured 2–30 day window and uses SQLite JSON1 support.


## Specialist audit console

The authenticated web sidebar includes a collapsible Specialist Tool Audit panel. After sign-in it loads ledger capacity status. Operators can filter the latest 100 events by specialist ID or correlation UUID and open a per-invocation trace. Full chain verification is an explicit action because it scans the entire ledger and can become expensive as history grows. All event fields are rendered through DOM text nodes, never as HTML. If the host has not injected the audit store, the panel reports that the API is unavailable without blocking chat. The panel exposes no write, delete, reset or archive controls.
