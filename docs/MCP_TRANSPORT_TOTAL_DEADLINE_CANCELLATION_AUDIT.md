# MCP Transport Deadline and In-Flight Cancellation — Residual Findings

## Current status

**Severity: Medium — the response-body deadline is bounded, but the complete request and in-flight cancellation are not.**

This report supersedes the earlier description of an entirely unbounded response body. At PR #1346 head `387912933e4519160e4027f144fd6f062f420c5c`, the pinned transport has a monotonic deadline for response-body consumption, including JSON and SSE reads. That is a meaningful improvement, but it is not an end-to-end request deadline.

## Confirmed implementation

In `core/mcp_pinned_transport.py`:

- `post_json()` computes `deadline = time.monotonic() + self.timeout` only after `connection.request()`, `connection.getresponse()`, and response-header acquisition have completed.
- JSON and SSE body readers call `_set_response_timeout()` before each read. That helper checks the remaining deadline and applies it to the underlying socket where available.
- SSE parsing remains bounded by line, event, and total response-size limits.
- The transport closes the connection in `finally`, and cleanup exceptions are suppressed so they do not replace the primary result or error.

In `core/mcp_client.py`:

- `_rpc()` and `call_tool()` remain synchronous.
- `call_tool()` has no deadline or cancellation parameter.
- The client records `outcome_unknown` when an exception occurs after execution-start audit and before a definitive response. It does not automatically replay the call.
- The client serializes protocol state and RPC correlation with a per-client reentrant lock.

In `core/structured_tool_protocol.py`, cancellation is checked before each tool invocation in a batch. It cannot interrupt a currently running synchronous invocation.

## Residual finding A: deadline does not cover DNS, connect, request write, or response headers

The body deadline starts after response headers are already available. DNS resolution occurs before connection creation and is also outside any monotonic deadline. Connect, TLS setup, request transmission, and `getresponse()` rely on socket inactivity timeouts rather than the same absolute request budget.

A slow or stalled resolver or endpoint can therefore occupy a worker beyond the configured request budget before body reading begins. A peer that trickles response headers may also extend header acquisition beyond the intended total timeout.

**Impact:** worker/thread capacity can remain occupied longer than the configured timeout. This is an availability/resource-exhaustion concern; no authorization bypass or remote code execution is established.

## Residual finding B: cancellation does not interrupt an in-flight MCP invocation

No cancellation token or active-connection cancellation handle is propagated from the agent/runtime layer through `MCPHTTPClient` to `PinnedMCPHTTPTransport`.

The structured tool protocol checks cancellation only between calls. If cancellation arrives while `MCPHTTPClient.call_tool()` is blocked in approval, token refresh, connect, request, or response reading, the active operation continues until it returns or its transport timeout fires. The caller cannot request that the active socket be closed through the MCP client API.

A local socket close would only interrupt local I/O; it cannot prove that a remote server which already accepted `tools/call` stopped its side effect. Existing `outcome_unknown` handling is therefore the correct conservative classification when dispatch may have occurred but no definitive response was received.

**Impact:** cancelled agent work can continue consuming resources and a consequential remote side effect can complete after the upstream task reports cancellation. The implementation must not describe local cancellation as remote rollback.

## Recommended remediation

1. Establish one monotonic request deadline before connection setup and pass the remaining budget into connect/TLS, request transmission, response-header parsing, and body reads.
2. Explicitly account for DNS: use a resolver with a real bounded/cancellable contract, or document and isolate the resolver limitation. Merely checking the deadline after synchronous `getaddrinfo` returns does not bound DNS duration.
3. Add a per-invocation cancellation handle that can atomically mark cancellation and close the active connection. Ensure registration/cleanup races cannot close a later request's connection.
4. Propagate cancellation and deadlines from the agent/tool runtime to MCP calls. Check cancellation before dispatch and during every bounded I/O phase.
5. Preserve audit semantics: before dispatch, cancellation is `cancelled_before_dispatch`; after dispatch may have begun without a definitive response, retain `outcome_unknown`. Never retry a non-idempotent call solely because the caller cancelled or timed out.
6. Define whether a cancellation request waits for local I/O shutdown or returns immediately with an explicit `cancellation_requested` / `outcome_unknown` status. Do not report confirmed remote cancellation without protocol-level confirmation.
7. Add deterministic tests for stalled DNS, connect/TLS, slow response headers, JSON/SSE body deadline, cancellation during an active read, cancellation racing connection registration/cleanup, and audit classification after dispatch.

## Verification boundaries

Reviewed at PR #1346 head `387912933e4519160e4027f144fd6f062f420c5c`:

- `core/mcp_pinned_transport.py`
- `core/mcp_client.py`
- `core/mcp_runtime.py`
- `core/oauth_mcp_connection.py`
- `core/structured_tool_protocol.py`
- `core/agent_execution_loop.py`
- `tests/test_mcp_pinned_transport.py`
- `tests/test_mcp_client_transport.py`
- `tests/test_oauth_mcp_connection.py`

Source inspection only. No local tests, slow-drip endpoint, blocked resolver, cancellation race, or live remote tool execution was run during this pass.
