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

When a `SpecialistToolAuditStore` is supplied to `build_conversation_runtime(..., specialist_tool_audit_store=...)`, Yuki mounts a read-only authenticated API:

- `GET /v1/specialist-tool-audit?after_sequence=0&limit=100` — bounded event page; optional exact `agent_id` and `correlation_id` filters.
- `GET /v1/specialist-tool-audit/correlations/{uuid}` — bounded correlated trace; supports `after_sequence` and `limit`.
- `GET /v1/specialist-tool-audit/status` — current entry count, configured capacity, remaining capacity and last sequence.
- `GET /v1/specialist-tool-audit/integrity` — full hash-chain verification; returns HTTP 409 when corruption is detected.

Every route requires a valid bearer session and `agents:read` or `agents:manage`. Requests are read-only; non-GET methods are rejected. Responses set `Cache-Control: no-store`. The API does not expose a mutation or deletion endpoint. The ledger is optional at runtime; if not configured, the routes are not mounted. Configure a dedicated private local database path and include the store in the host's resource lifecycle if the host manages explicit closeable resources.


## Specialist audit console

The authenticated web sidebar includes a collapsible Specialist Tool Audit panel. After sign-in it loads the ledger's capacity status. Operators can filter the latest 100 events by specialist ID or correlation UUID and open a per-invocation trace. Full chain verification is deliberately manual because it scans the entire ledger and can become expensive as history grows. The UI renders all returned fields through DOM text nodes; it does not interpret audit data as HTML. If the host has not injected the audit store, the panel reports that the API is unavailable without blocking conversations. The panel exposes no write, delete, reset or archive controls.


## Reliability metrics and trends

The read-only operations API also exposes `GET /v1/specialist-tool-audit/metrics?window_seconds=86400&sample_limit=5000` and `GET /v1/specialist-tool-audit/trends?days=7&minimum_terminal_events=5`. These endpoints use the same `agents:read` / `agents:manage` permission gate. Counts are exact over the selected UTC time window. Latency summaries use only the newest bounded terminal-event sample and are explicitly reported with sample counts/truncation. A missing duration is not inferred. New manifest-authorized invocation completion/failure events record monotonic elapsed milliseconds as bounded integer metadata; task text, tool arguments, workspace contents and prompts remain excluded.

Daily signals are conservative indicators, not an automated diagnosis or action trigger: fewer than the configured minimum terminal events is `insufficient_data`; failure/denial rates at or above 20% are `degradation`; rates at or above 50% are `severe_degradation`. Denials count as unsuccessful terminal outcomes. Metrics do not start, stop, route or revoke specialists. Operators should inspect correlation traces before taking action. The metrics endpoint has bounded latency sampling; trend aggregation is exact for the configured 2–30 day window and relies on SQLite JSON1 support.


## Canonical web startup

The supported `yuki web` command dispatches through `main.py` → `yuki_cli.py` → `api.launcher.create_app()`. The canonical launcher now creates the private workspace database `specialist-tool-audit.sqlite3` and injects its `SpecialistToolAuditStore` into the shared authenticated API runtime, enabling the audit status/history/metrics routes and sidebar panel. The legacy `scripts/run_web.py` is not the canonical web entry point.

The default web profile still exposes no specialist worker tools and does not start background specialist processes. Therefore the ledger can be empty until a separately configured, trusted host worker uses the manifest-authorized gateway with this same store. Store/API/UI composition is wired; production worker provisioning and the real host process adapter remain explicit deployment steps.
