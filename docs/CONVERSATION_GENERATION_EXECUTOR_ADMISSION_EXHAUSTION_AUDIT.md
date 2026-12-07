# Conversation generation admission and executor exhaustion audit

**Status:** Application-layer mitigation implemented; deployment-wide controls remain required  
**Severity:** High availability risk for authenticated deployments  
**Scope:** ASGI conversation API and synchronous conversation service  
**Reviewed revision:** `78d6435fc29133a88aff9f5c4d7ee18b5bf5f8d4`

## Finding

The streaming API's active-generation registry was keyed by the complete tuple `(owner_id, conversation_id, request_id)`. It rejected an exact duplicate, but did not bound distinct requests or conversations. The non-streaming route had no corresponding admission control.

Each accepted generation was submitted with `asyncio.to_thread`. In `ConversationService.reply`, the service acquired a database generation lease and started a dedicated lease-heartbeat thread before entering `_reply_unleased`. That method then held a service-instance-wide `threading.RLock` around recovery, model execution, and persistence. Consequently, distinct generation requests could occupy the event loop's shared default executor workers while waiting for the same service lock, and could start heartbeat threads while waiting. Enough authenticated requests across distinct conversations could consume executor capacity needed by unrelated operations such as session resolution and ordinary database-backed API calls. Further submissions could accumulate in the executor's work queue.

The per-conversation database lease prevents concurrent generation in one conversation; it does not bound the number of different conversations submitted by one API process. The exact-request active map is likewise not an admission limit.

## Mitigation implemented

- Added a process-local bounded generation admission slot to `YukiConversationAPI`.
- Both streaming and non-streaming generation routes must acquire the slot non-blockingly **before** submitting generation work to `asyncio.to_thread`.
- Excess requests receive HTTP `429` with the stable error `generation_capacity_exhausted`; they do not enter the executor queue or start service-level lease heartbeats.
- Cancellation handling now shields the underlying executor future and retains the generation slot until the worker thread actually exits. Cancelling an ASGI task cannot terminate a `to_thread` worker; releasing the slot at request-task cancellation would otherwise permit more background generations than the configured capacity.
- Added a regression test that cancels a non-streaming request while its worker is blocked and verifies the slot remains occupied until the worker completes.
- The default capacity is one, matching the existing service-instance-wide generation lock. This avoids creating a misleading larger queue in front of a lock that serializes all generations anyway.
- Added an API regression test covering both streaming and non-streaming rejection when capacity is occupied.

## Residual risks and deployment requirements

This is a per-`YukiConversationAPI` instance guard, not a distributed quota. Multiple worker processes or replicas each have their own slot. Direct callers of `ConversationService.reply` also bypass this API guard. Production deployments should additionally enforce authenticated per-user request rates and a deployment-wide generation concurrency/budget limit at a trusted gateway or shared admission service. If the service lock is later replaced with per-conversation concurrency, revisit the slot capacity and fairness model rather than simply increasing it.

The API currently returns `429` without a `Retry-After` value; clients should use bounded exponential backoff. Metrics should distinguish rejected admission, executor queue delay, generation duration, and provider latency.

## Validation

Regression coverage now includes admission rejection for both routes and cancellation retaining the slot through worker completion. No local test command was run as part of this audit pass. CI status must be checked against the resulting commit before treating the change as validated. Existing CI checks on the reviewed parent revision were partially complete and are not evidence for this new change.
