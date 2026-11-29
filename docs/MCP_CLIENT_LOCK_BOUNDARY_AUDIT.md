# MCP Client Lock-Boundary and Deadlock Audit

## Scope

Reviewed `core/mcp_client.py`, `tests/test_mcp_client_auth.py`, `tests/test_mcp_client_transport.py`, and `tests/test_mcp_execution_audit.py`. Focus: the `threading.RLock` lifecycle and interactions with user-supplied approval, audit, and credential callbacks.

## Findings

### 1. External approval and audit callbacks execute while the protocol lock is held

`call_tool()` acquires `_state_lock` and holds it through argument validation, the user-supplied `approver`, the `execution_audit` start event, the remote RPC, and the completion/unknown-outcome audit event.

A slow callback therefore blocks every other operation on the same client, including harmless protocol reads. More importantly, if a callback synchronously waits for a worker thread that calls the same client, that worker blocks on `_state_lock` while the callback waits for it: a cross-thread deadlock cycle.

The re-entrant nature of `RLock` only permits same-thread re-entry; it does not prevent this cross-thread wait cycle.

### 2. Credential provider also runs inside the protocol lock

`_rpc_locked()` calls `_authorization_header()`, which invokes the injected `access_token_provider`. A provider that blocks on another thread using the client can create the same lock cycle. Token refresh latency also extends the serialized critical section.

### 3. The network request is serialized under the lock

This part is intentional in the current design: the client has one mutable session identifier, initialization state, and monotonically increasing request ID, and it correlates each synchronous response against that ID. Existing regression coverage explicitly verifies concurrent RPC serialization and atomic initialization transitions.

Simply removing the lock or allowing parallel RPCs would risk session-header races, response/request correlation errors, and initialization interleaving. A safe redesign needs distinct lifecycle/state coordination and request serialization semantics, not a blanket lock removal.

## Severity and exploitability

This is a reliability/availability and integration deadlock risk, not evidence of an unauthenticated remote exploit. The risk requires a supplied callback (approval, audit, or token provider) to block while waiting for work that needs the same client, or to remain slow long enough to stall other operations. Since these callbacks are injected integration boundaries, their behavior is not guaranteed by the client.

## Remediation design

1. Keep a dedicated RPC serialization primitive for the current single-session synchronous transport, preserving response correlation.
2. Do not invoke approval or durable audit callbacks while holding the protocol state lock. Use a staged call flow: snapshot/validate state, run approval outside locks, persist the start audit outside locks, then reacquire state coordination and revalidate initialization/session eligibility immediately before dispatch.
3. If the state changed after the start audit was persisted, record a definitive not-dispatched/failed outcome; do not mislabel it as an unknown remote outcome.
4. Obtain/refresh credentials outside the state lock, then validate and attach the resulting bearer token to the serialized request. Define behavior for token expiry during the wait for the RPC serialization primitive.
5. Preserve the current no-blind-retry rule and the distinction between explicit remote failure, pre-dispatch failure, and ambiguous post-dispatch outcome.
6. Add deterministic tests where each injected callback waits for a second thread attempting a benign operation on the same client. Verify no callback is invoked while the state lock is held, and retain the existing concurrent correlation and initialization-race tests.

## Initial audit decision

No blanket lock removal was made. The current lock protects real protocol invariants, and a safe callback-boundary refactor must also handle lifecycle changes between approval, audit, and dispatch.

## Validation

The reviewed tests include coverage for concurrent RPC correlation, atomic initialization transitions, approval argument snapshotting, audit failures, and credential injection. No local test run is claimed for this audit pass.


## Additional correctness finding: pre-dispatch failures are classified as ambiguous

The token provider is invoked by `_rpc_locked()` before `post_json()`. If the provider raises or returns an invalid token during `call_tool()`, the exception propagates into the generic RPC exception handler in `_call_tool_locked()`, which records `outcome_unknown`. In this path the transport has not been called, so the remote tool was not dispatched and its outcome is not ambiguous.

The same generic handler can also classify a local pre-dispatch failure as unknown if it occurs before the transport call. This is a lifecycle/audit correctness defect in addition to the lock-coupling risk.

### Required correction

- Introduce a dedicated sanitized pre-dispatch exception for credential acquisition/validation and state revalidation failures.
- Ensure the transport invocation boundary is explicit. Only failures after entering `post_json()` should be eligible for `outcome_unknown`; the transport itself must continue to signal ambiguous delivery when it cannot establish whether bytes reached the server.
- Record a terminal blocked/not-dispatched event for pre-dispatch failures. The audit store already accepts `execution_blocked`, but the `MCPExecutionAudit` adapter currently does not; extend its event allowlist and add regression coverage.
- Preserve `execution_started` before the dispatch attempt so the audit lifecycle remains durable. A pre-dispatch failure after that event should close the record with `execution_blocked`, not `outcome_unknown`.
- Test provider exceptions, malformed credentials, and initialization/session invalidation between approval and dispatch. Assert zero transport calls and a blocked terminal audit event.
- Keep the callback-boundary refactor staged: approval and audit callbacks must run without the protocol-state lock; the RPC serialization lock must still protect request IDs, session headers, and lifecycle transitions.

No production code change was made for this additional finding in this audit pass; changing callback and lock ordering without a complete state-transition design could weaken the existing single-session invariants.


## Remediation progress — callback boundaries and pre-dispatch outcomes

The first staged implementation is now committed:

- `call_tool()` checks initialization under the state lock before approval, then invokes the approver outside the lock.
- The durable `execution_started` audit callback runs outside the state lock.
- The client reacquires the state lock and revalidates initialization immediately before the RPC, keeping the final lifecycle check atomic with request dispatch and preserving serialized request IDs/session correlation.
- Completion, remote-failure, blocked, and unknown-outcome audit callbacks run after the RPC lock scope has exited.
- A dedicated `MCPPreDispatchError` distinguishes credential-provider rejection and a failed final initialization recheck from transport/remote ambiguity.
- Pre-dispatch failures after the start event are closed with `execution_blocked`; the `MCPExecutionAudit` adapter now accepts that event. They are no longer mislabeled `outcome_unknown`.
- Added deterministic cross-thread regression coverage: the approver starts a worker that must acquire the client's state lock before the callback can return. Added credential-provider failure coverage asserting the transport is never called and the lifecycle ends as blocked.

### Remaining boundary

The injected access-token provider is still invoked inside `_rpc_locked()`, and therefore still runs under the protocol-state lock. That issue is intentionally not marked fixed in this commit. Moving token acquisition outside the lock requires carrying a per-request authorization snapshot through every RPC path, including both phases of initialization, while ensuring each request obtains exactly one fresh credential and the header/session snapshot remains consistent. It remains a separate remediation item.

The final state recheck is deliberately adjacent to the serialized RPC dispatch. No request retry was added, and transport failures after entering the transport continue to be classified as potentially ambiguous.


## Remediation progress — credential callback moved outside state lock

The follow-up implementation moves access-token acquisition out of the protocol-state lock for all supported request paths:

- `_rpc()` obtains the authorization header before acquiring `_state_lock`, then passes the immutable per-request header snapshot into `_rpc_locked()`.
- `call_tool()` obtains credentials after the durable start event and before its final state revalidation/serialized dispatch. Credential failure therefore closes the audit lifecycle as `execution_blocked` and cannot reach the transport.
- `list_tools()` performs its initialization checks under the lock, obtains credentials outside it, and rechecks before dispatch.
- Initialization now uses an explicit `_initializing` lifecycle flag and a condition variable. It releases the state lock while acquiring credentials and performing each handshake request. Public tool operations wait for the initialization transition to complete, preserving the existing guarantee that a tool operation cannot interleave between the initialize response and initialized notification.
- The request ID, session ID, protocol header snapshot, transport call, and response correlation remain protected by the same serialized state-lock section.
- Added a cross-thread test in which the token provider waits for a worker that acquires the state lock; this must complete before the provider returns.

### Remaining verification

The implementation has been pushed, but the GitHub CI matrix must validate the existing concurrent RPC correlation and initialization-transition tests along with the new callback regression. No local test execution is claimed. If CI exposes a lifecycle regression, fix it before considering this finding closed.


## Additional lifecycle hardening — explicit reinitialization

Review of the callback refactor found that an explicit second `initialize()` transition cleared `_initialized` but retained the previous `session_id`. The next initialize request could therefore carry a stale `Mcp-Session-Id` header. The transition now clears the prior session identifier atomically when it marks initialization in progress. A regression test performs two successful initialization handshakes and asserts that the second initialize request has no stale session header and adopts the new session identifier.


## Audit adapter allowlist correction and concurrent-write coverage

A follow-up integration review found a mismatch: `SQLiteApprovalAuditLog` accepted `execution_blocked`, and `MCPHTTPClient` emitted it for pre-dispatch credential failures, but `MCPExecutionAudit._EVENTS` did not include it. The adapter therefore rejected the terminal event, leaving a started execution unresolved even though the remote call had never been dispatched. The adapter allowlist now includes `execution_blocked`.

Regression coverage now exercises a real `MCPExecutionAudit` backed by SQLite: a token-provider failure must persist `execution_started` followed by `execution_blocked`, preserve the hash chain, and make zero transport calls. A separate concurrent-writer test interleaves two invocation lifecycles through the same adapter and verifies distinct invocation hashes, complete terminal events, and a valid hash chain. These tests have been committed; CI results are still required before claiming they pass.


## Session-generation binding for approval and dispatch

A session-boundary race was confirmed: `call_tool()` could validate an initialized session, run the external approval callback, and then dispatch after a concurrent explicit reinitialization. The final initialized-state check alone was insufficient because it accepted the newly initialized session, even though approval had occurred against the prior session context.

The client now maintains a monotonically increasing session generation. It increments when explicit initialization begins and when an established session is invalidated by HTTP 404. `call_tool()` snapshots the generation before invoking approval and compares it again under the serialized state lock immediately before dispatch. If the generation changed, the operation is not sent and its durable lifecycle is closed with `execution_blocked`. This preserves callback execution outside the state lock while preventing an approval from silently crossing session boundaries.

A regression test reinitializes the client inside the approval callback and verifies that only the initialize handshake reaches the transport, the tool call is blocked, and the audit sequence ends in `execution_blocked`. CI verification remains pending.


Session-generation invalidation also covers server-issued session identifier rotation: whenever a response changes the active session ID, the generation advances under the protocol lock. Thus an operation approved before another serialized request rotates the session cannot dispatch using the replacement session context.


## Credential freshness at the serialized dispatch boundary

The access-token provider now supports two return forms:

- A legacy bearer-token string. This preserves existing integrations but carries no verifiable expiry metadata; the client cannot infer expiry from an opaque token.
- A pair `(token, expires_at)`, where `expires_at` is an absolute `time.monotonic()` deadline. Invalid expiry metadata is rejected.

For expiry-aware credentials, the client checks the deadline when credentials are acquired and checks it again under the protocol-state lock immediately before entering `post_json()`. If the token expires while waiting to acquire the serialized dispatch lock, the request is rejected locally with `MCPPreDispatchError`; for an approved tool invocation, the durable audit lifecycle closes with `execution_blocked` and the transport is not called. No automatic refresh/retry is attempted at this boundary because refreshing while holding the state lock would reintroduce the callback deadlock risk.

Regression tests cover accepted expiry metadata, already-expired credentials, and a token that is valid when acquired but expired by the final pre-transport check. The expiry-aware tuple is an additive provider contract; integrations returning only strings remain responsible for ensuring their tokens have sufficient lifetime. CI verification is still required; no local test execution is claimed.


## Session-bound credential snapshots for discovery and protocol requests

A further concurrency pass found that expiry checking alone did not bind a credential snapshot to the session for which the request was prepared. In particular, `list_tools()` checked initialization, released the lock to obtain credentials, and then rechecked only that the client was initialized. If explicit reinitialization completed during the provider callback, discovery could have been sent to the replacement session using credentials acquired before that transition.

The generic `_rpc()` path had the same gap for any caller that acquired credentials before a session-generation change. Both paths now snapshot `_session_generation` before invoking the external credential provider and compare it again under the state lock immediately before dispatch. A mismatch raises a pre-dispatch error and never enters the transport. The approved `call_tool()` path already binds approval to the generation and continues to do so independently.

A deterministic regression test makes the token provider trigger a complete reinitialization while `list_tools()` is obtaining credentials. It asserts that only the initialize handshake is sent and no `tools/list` request crosses the session boundary. This also demonstrates why session-generation validation must cover discovery requests, not only side-effecting tool calls.

Credential providers still return opaque identity-bearing tokens; the client can validate syntax and optional expiry but cannot infer whether a provider changed the authenticated principal. Integrations must ensure refreshed tokens represent the intended principal for the MCP server. CI verification is pending; no local test execution is claimed.


## Authenticated-principal continuity contract

Opaque bearer tokens do not let the MCP client prove that a refreshed credential belongs to the same account as the credential used to establish the session. A session-generation check prevents stale credentials crossing a local session transition, but it cannot detect a token provider that silently changes principals while keeping the same session generation.

The client now offers an opt-in fail-closed contract through `require_principal_binding=True`. In this mode, the provider must return a three-item tuple `(token, expires_at, principal_id)`; `expires_at` is a monotonic deadline and `principal_id` is a stable, opaque, non-empty ASCII identifier of at most 256 characters. The principal is bound when the initialize request is prepared. Subsequent protocol requests, discovery, and approved tool calls must present the same identifier. A mismatch is rejected before transport dispatch. A deliberate reinitialization clears the prior binding and may establish a different principal. The identifier is never included in error text or audit events.

For compatibility, strict binding defaults to disabled. Existing token strings and two-item expiry tuples continue to work, but provide no client-verifiable account continuity guarantee; the integration remains responsible for ensuring principal continuity. The client deliberately does not decode JWT claims or infer identity from opaque token contents. Integrations should use a stable, non-PII subject key scoped to the authorization issuer and MCP audience. Strict-mode tests cover missing identity metadata, principal switching, same-principal refresh, and deliberate rebinding on reinitialization. CI verification remains pending; no local test execution is claimed.
