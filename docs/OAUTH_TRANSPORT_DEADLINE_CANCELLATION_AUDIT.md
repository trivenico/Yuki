# OAuth HTTP Transport Deadline and Cancellation Audit

## Scope

Reviewed `core/oauth_http_transport.py`, its three request paths, the OAuth transport tests, and the corresponding pinned MCP transport implementation.

## Change delivered

The OAuth transport now applies an absolute monotonic deadline to response-body reads in:

- `request_json`
- `request_form`
- `request_form_status`

Before each bounded read, it calculates the remaining budget and updates the underlying response socket timeout when the standard-library response exposes that socket. It uses incremental `read1` reads where available, caps the total body size, and fails with the stable `oauth_response_deadline_exceeded` error when the body phase exceeds its budget.

Regression tests cover a successful incremental read with a decreasing remaining timeout and an expired deadline. The existing cleanup-failure regression remains in place.

## Residual limitations

This is a response-body deadline, not a hard end-to-end request deadline.

1. **DNS resolution:** `_resolve_public_ip` calls the configured resolver synchronously before the connection is created. A slow or stuck resolver can exceed the configured timeout. A Python thread timeout would only abandon the waiter; it would not reliably stop the resolver call. A production fix should use a resolver with a real deadline/cancellation contract or an explicitly managed resolver service.
2. **Connection and TLS handshake:** the pinned connection uses a socket timeout, which limits individual blocking socket operations but is not one shared absolute deadline across connect and TLS setup.
3. **Request write and response headers:** `connection.request` and `connection.getresponse` run before the response-body deadline is created. A slow peer can therefore consume additional time before body reading begins.
4. **Cancellation:** the synchronous transport exposes no cancellation token or active connection-abort handle. Closing a local connection cannot prove that a remote OAuth provider did not process a request.
5. **Ambiguous OAuth side effects:** callers must not blindly retry token exchange or revocation after a transport failure where the provider may already have processed the request. Reconciliation and provider-specific idempotency guarantees are required.

## Recommended next engineering step

Introduce a shared request context with an absolute monotonic deadline and cancellation signal, then thread it through DNS resolution, connection establishment, TLS, request writing, header parsing, and body reads. The resolver must provide actual bounded execution rather than relying on a timed wait around an uninterruptible resolver thread. Preserve pinned-IP validation, TLS hostname verification, redirect rejection, response-size limits, and conservative handling of ambiguous remote outcomes.

## Validation

- Added deterministic tests for the response-body deadline and remaining-time propagation.
- GitHub Actions checks were queued when this report was written; no local test run is claimed.


## Resolver implementation decision

The MCP and OAuth transports have the same fundamental resolver constraint: both default to synchronous `socket.getaddrinfo` and both need to validate every returned address before pinning one public IP. The repository currently has no asynchronous/cancellable DNS dependency or resolver service, and its base dependency set is intentionally small. A `ThreadPoolExecutor` plus `Future.result(timeout=...)` is not a cancellation implementation: the worker can remain blocked in the OS resolver after the caller times out, and repeated requests can exhaust the worker pool. A daemon thread has the same unbounded-resource problem.

No dependency or subprocess-based resolver was introduced in this pass. A subprocess can be terminated, but adds process lifecycle, IPC, platform-specific behavior, and resolver-result validation requirements; it should be designed and tested as a dedicated component rather than hidden inside either HTTP transport. The safe next decision is to select a resolver with documented cancellation/deadline semantics or deploy a separately supervised resolver service, then share that resolver contract across MCP and OAuth.

## Cross-transport comparison

Both transports currently enforce bounded response sizes and response-body deadlines, and both pin validated public DNS answers while preserving the hostname for TLS verification. Their request deadlines are still phase-local: DNS, TCP/TLS setup, request writes, and response-header acquisition do not share one absolute budget. This report deliberately does not describe the body deadline as end-to-end cancellation. The next implementation should introduce one shared request-deadline abstraction only alongside phase-aware connection hooks and a cancellable resolver contract; extracting a helper around body reads alone would not close the material gap.

## Latest regression coverage

- Added explicit deadline-expiry tests for `request_form` and `request_form_status`, complementing the existing JSON-path tests.
- These tests are committed; they have not been run locally in this session.
