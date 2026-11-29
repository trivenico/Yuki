# SSE Event-Queue Saturation Can Strand Completed Conversation Requests

**Severity:** P2 — availability / request-lifecycle exhaustion  
**Status:** Fixed on the assessment branch; CI verification pending  
**Affected code:** `api/conversations.py`, `YukiConversationAPI._stream_reply`

## Finding

The streaming endpoint uses a bounded `asyncio.Queue(maxsize=64)` to decouple synchronous model generation from asynchronous SSE delivery. Producer callbacks schedule queue insertion on the event loop. When the queue is full, the producer-side callback drains queued events and inserts a `stream_consumer_too_slow` error event.

The worker's `finally` block previously scheduled the sentinel with an unconditional `events.put_nowait(sentinel)`. If the queue was full when that callback ran, `asyncio.QueueFull` was raised from the event-loop callback. The worker had already exited and removed its active-generation entry, but the response coroutine remained blocked forever on `events.get()` because no sentinel would arrive.

This is reachable when a provider produces a burst of deltas faster than the client can consume them. The overflow handling does not guarantee that the queue remains non-full until the later sentinel callback: later scheduled producer callbacks can refill the queue before the sentinel callback is processed.

## Impact

A slow or bursty streaming session can leave its HTTP response open after generation has ended. The runtime counts the request as active until the ASGI call returns, so repeated occurrences can consume request/task resources and prevent graceful shutdown from draining within its configured timeout. This is an availability issue, not an authentication bypass or cross-user data exposure.

## Remediation

The worker now schedules an asynchronous `events.put(sentinel)` task on the event loop. The insertion waits for the consumer to make room and therefore cannot lose the terminal wake-up solely because the bounded queue is full.

A regression test replaces the stream queue with a one-item queue, emits a burst of deltas, slows the response consumer, and asserts that the stream terminates with the expected slow-consumer error event.

## Validation

- Regression test added in `tests/test_conversation_api.py`.
- CI was triggered on the updated PR head; results are pending.
- No local test execution is claimed.
