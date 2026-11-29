# Streaming response-start failure reservation cleanup audit

**Severity:** Availability / bounded-state lifecycle defect  
**Status:** Fixed in the ASGI conversation API  
**Reviewed revision:** `9791f3b628b02b088360ca3185e24bf31b96ebe2`

## Finding

The streaming route inserted an entry into `_active_generations` before sending `http.response.start`. The background worker was created only after that ASGI send completed. If the server's send callable raised (for example, because the client disconnected while response headers were being emitted), control left the function before the worker's `finally` block could remove the registry entry.

This left a stale active-generation reservation keyed by owner, conversation, and request ID. It could cause retries using that request ID to receive a false `generation_already_active` response and retained per-request state for each failed response-start attempt.

## Remediation

- Wrapped the initial ASGI response-start send in failure cleanup.
- On any `BaseException` before worker creation, remove the reservation only if the registry still maps the key to this request's exact cancellation event. This identity check prevents cleanup from deleting a replacement entry.
- Re-raise the original exception/cancellation.
- The enclosing generation-admission wrapper continues to release its capacity slot.

## Regression coverage

Added `test_stream_response_start_failure_releases_active_reservation`. It simulates an ASGI send failure at `http.response.start`, asserts the active registry is empty, and verifies the generation slot is available again.

## Validation

The test is committed, but no local test execution was performed during this pass. Check GitHub Actions for the resulting head before treating this change as CI-verified.
