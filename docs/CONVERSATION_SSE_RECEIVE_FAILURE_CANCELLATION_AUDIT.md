# Streaming Conversation ASGI Receive-Failure Cancellation Audit

**Severity:** Medium (P2)  
**Area:** Streaming request lifecycle and provider resource cancellation  
**Affected code:** `api/conversations.py::YukiConversationAPI._stream_reply_admitted`  
**Status:** Remediated on the PR branch; CI pending.

## Finding

The streaming endpoint watched ASGI `receive()` for `http.disconnect` and set the generation cancellation event when that event arrived. However, an exception raised by the ASGI receive callable (for example, a transport-level `OSError`) terminated the watcher without setting cancellation. The response consumer could continue waiting for worker events while the synchronous provider generation remained active.

This left the generation running without a usable client transport and did not consistently classify receive failures as a cancellation boundary.

## Remediation

The streaming disconnect watcher now re-raises `asyncio.CancelledError` for normal task shutdown but catches other receive exceptions, sets the per-generation cancellation event, and exits cleanly. The response handler retains ownership of the watcher and awaits it during cleanup.

## Regression coverage

`test_stream_receive_failure_signals_generation_cancellation` simulates a receive exception after the request body has been read. A blocking fake generation observes the cancellation predicate, returns a cancelled result, and the test verifies the cancelled SSE event, active-registry cleanup, and generation-slot reuse.

## Remaining boundary

Cancellation remains cooperative. A provider call blocked in synchronous I/O must have a transport-level timeout or close mechanism to return promptly; setting a threading event alone cannot interrupt arbitrary blocking I/O.

## Validation

The regression test has been added to the repository suite. No local test execution is claimed. GitHub Actions validation for the updated PR head is pending.
