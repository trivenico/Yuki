# Synchronous API executor admission exhaustion audit

**Status:** Application-instance mitigation implemented  
**Severity:** High availability risk under authenticated request bursts  
**Reviewed revision:** `9557e9d44d4f7fbc7856e0c71e14af84317df92b`

## Finding

The conversation API offloaded synchronous work through `asyncio.to_thread`, which uses the event loop's shared default executor. Before this change, session resolution (`resolve_session`) was submitted for every authenticated request without admission control. Login password verification, logout, conversation listing/creation/history, and cancellation ownership checks also submitted synchronous work without a shared bound. The generation route now has its own admission slot, but that does not protect the executor from these other API routes.

A burst of authenticated requests can therefore enqueue more synchronous API operations than the executor can service promptly. In particular, expensive password verification and database operations can compete with session checks and unrelated work sharing the event loop executor. The default executor's worker count is finite, but its submission queue is not an application-level overload policy.

## Mitigation implemented

- Added a process-local bounded semaphore for ordinary synchronous API offloads, with a capacity of eight in-flight submissions.
- Routed login, session resolution, logout, conversation list/create/history, and cancellation ownership checks through a common `_run_sync` helper.
- Admission is non-blocking and happens before `asyncio.to_thread`; when full, the request receives HTTP `503` with the generic `server_busy` error.
- The helper shields the executor task and, if the HTTP task is cancelled, waits for the underlying thread to finish before releasing its slot. This is necessary because cancelling an asyncio task does not stop a running worker thread.
- Added a cancellation regression test proving that the slot remains occupied until the blocked worker exits.
- Added regression tests for fail-fast behavior when all slots are occupied and slot release after a successful operation.

## Residual risks

The semaphore is local to one `YukiConversationAPI` instance. Multiple ASGI workers each have their own capacity. This bounds per-instance API submissions, not all work sharing the process executor: embedding code and other application components may submit directly to the same executor. Production deployments should use server/gateway request concurrency limits, per-user login throttling, and process-wide metrics for executor queue delay and saturation. A dedicated executor for API database/auth work may provide stronger isolation from unrelated event-loop consumers. If the ASGI server repeatedly cancels request tasks during shutdown, shielded synchronous operations can delay task cancellation until their bounded worker operation returns; keep database and authentication calls themselves bounded.

The capacity of eight is an initial conservative bound, not a measured throughput optimum. Tune it against the deployed executor size, database connection limits, authentication KDF cost, and workload latency. The provider catalog/selection callbacks are synchronous and currently execute directly on the event loop; they should be bounded or explicitly documented as fast, non-blocking callbacks in a separate review.

## Validation

Regression tests were added. No local test command was run during this pass. CI must complete successfully on the resulting PR head before this mitigation is considered validated.
