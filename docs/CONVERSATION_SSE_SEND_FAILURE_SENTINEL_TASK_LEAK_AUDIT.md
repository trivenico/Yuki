# Conversation SSE Completion Task Leak Audit

## Finding

The streaming worker's `finally` block previously scheduled `asyncio.create_task(events.put(sentinel))` to signal completion. This is safe only while a consumer remains active. If an ASGI `send()` fails while transmitting an SSE body, the response handler exits its event-consumption loop, sets cancellation, and waits for the synchronous worker. If the bounded event queue is full at worker completion, the scheduled `put()` waits forever because no consumer remains to make room. The orphaned asyncio task retains the queue and event-loop task state.

This is a resource-lifecycle defect on the client-disconnect/error path. It does not require the generation worker itself to remain blocked.

## Remediation

The worker's loop-thread completion callback now makes room in the bounded queue if necessary and inserts the terminal sentinel synchronously with `put_nowait()`. It no longer creates a potentially permanent background task. If the client has already disconnected, queued intermediate events may be discarded because no response consumer remains; the worker still completes and the generation admission slot is released normally.

## Regression coverage

Added `test_stream_send_failure_does_not_leak_blocked_sentinel_task`. It constrains the event queue to one item, produces a burst of deltas, simulates an ASGI send failure during SSE body transmission, and asserts the request exits within a deadline, the active-generation registry is empty, and the generation admission slot is reusable.

## Scope and remaining considerations

This change addresses the completion-sentinel task leak when the response consumer has exited. It does not change provider cancellation guarantees: a provider/model call that does not cooperate with cancellation can still take time to finish, and the API deliberately retains generation admission until its worker thread exits.

## Validation

The regression test was added to the repository test suite. No local test execution is claimed here; CI for the updated commit must provide validation.
