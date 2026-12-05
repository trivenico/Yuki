# Conversation SSE Completion Task Leak Audit

## Finding

The streaming worker's `finally` block previously scheduled `asyncio.create_task(events.put(sentinel))` to signal completion. This is safe only while a consumer remains active. If an ASGI `send()` fails while transmitting an SSE body, the response handler exits its event-consumption loop, sets cancellation, and waits for the synchronous worker. If the bounded event queue is full at worker completion, the scheduled `put()` waits forever because no consumer remains to make room. The orphaned asyncio task retains the queue and event-loop task state.

This is a resource-lifecycle defect on the client-disconnect/error path. It does not require the generation worker itself to remain blocked.

## Remediation

The worker's loop-thread completion callback now creates a tracked asynchronous sentinel insertion task so queued terminal events are not discarded merely to make room for the sentinel. The response handler owns these completion tasks and cancels/awaits any still pending task in its `finally` block. Thus a normal slow consumer can drain the queue and receive the terminal event, while a client disconnect cannot leave a blocked sentinel task behind.

## Regression coverage

Added `test_stream_send_failure_does_not_leak_blocked_sentinel_task`. It constrains the event queue to one item, produces a burst of deltas, simulates an ASGI send failure during SSE body transmission, and asserts the request exits within a deadline, the active-generation registry is empty, and the generation admission slot is reusable.

## Scope and remaining considerations

This change addresses the completion-sentinel task leak when the response consumer has exited. It does not change provider cancellation guarantees: a provider/model call that does not cooperate with cancellation can still take time to finish, and the API deliberately retains generation admission until its worker thread exits.

## Validation

The regression test was added to the repository test suite. No local test execution is claimed here; CI for the updated commit must provide validation.
