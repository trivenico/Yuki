# OAuth durable dispatch-lease and revocation design

## Status

Design and integration boundary identified; implementation is not yet complete. This document intentionally does not claim that disconnect currently drains in-flight MCP requests or prevents a previously acquired token from being dispatched.

## Current race

The OAuth MCP manager refreshes and reads a credential from `SQLiteOAuthCredentialVault`, then returns a bearer token to `MCPHTTPClient`. The client performs protocol validation and later calls its HTTP transport. Meanwhile, `OAuthDisconnectService` reads the same credential, attempts remote revocation, and deletes the local credential.

Deleting the vault row does not invalidate a token already copied into a request's authorization header. The request can therefore reach the provider after local disconnect has completed. The connection registry is a separate metadata store and cannot independently coordinate this race.

## Required invariant

For each `(owner_id, provider_id, account_id)`:

1. Once disconnect's revoking transition commits, no new dispatch lease can be acquired.
2. A dispatch may send an OAuth bearer token only while holding a live durable lease for the same connection generation.
3. Disconnect does not report a fully drained disconnect while live leases remain.
4. Local credential deletion is version-fenced and happens only after the revoking transition has blocked new leases.
5. A remote request that was already dispatched is never described as cancelled merely because its local lease expired, its socket closed, or its credential was deleted.

## Storage model

Add lifecycle and lease tables to the *same SQLite database file* used by `SQLiteOAuthCredentialVault`, so acquisition, revocation, and credential generation checks share one transactional serialization point.

Suggested lifecycle table:

```sql
CREATE TABLE oauth_connection_lifecycle (
  owner_id TEXT NOT NULL,
  provider_id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  generation INTEGER NOT NULL CHECK (generation > 0),
  state TEXT NOT NULL CHECK (state IN ('active', 'revoking', 'disconnected')),
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (owner_id, provider_id, account_id)
);
```

Suggested lease table:

```sql
CREATE TABLE oauth_dispatch_leases (
  lease_id TEXT PRIMARY KEY,
  owner_id TEXT NOT NULL,
  provider_id TEXT NOT NULL,
  account_id TEXT NOT NULL,
  generation INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  created_at INTEGER NOT NULL,
  FOREIGN KEY (owner_id, provider_id, account_id)
    REFERENCES oauth_connection_lifecycle(owner_id, provider_id, account_id)
);
CREATE INDEX oauth_dispatch_leases_connection
  ON oauth_dispatch_leases(owner_id, provider_id, account_id, expires_at);
```

Lease rows contain no tokens. Lease identifiers must be cryptographically random, and lease acquisition must use `BEGIN IMMEDIATE` to serialize against disconnect.

## Dispatch protocol

1. The manager resolves/refreshed credentials and records the credential version and connection generation.
2. Immediately before transport dispatch, the MCP client enters a vault-provided dispatch-lease context.
3. The vault begins an immediate transaction, verifies the credential row/version and lifecycle state is `active`, removes only leases that are safely expired under the configured request-duration policy, inserts a lease for the current generation, and commits.
4. Only after successful lease acquisition may the client call `post_json`.
5. The lease is released in a `finally` block after the transport call returns or raises.
6. If acquisition fails, the request is a pre-dispatch rejection. If transport dispatch began and then failed, the existing outcome-unknown handling remains mandatory.

The lease context must cover the full synchronous transport operation, including response-body consumption, not just header construction. It must be used for initialize, notifications, list-tools, and tool-call requests.

## Disconnect protocol

1. In one immediate transaction, verify the current credential version and transition lifecycle `active -> revoking`. This is the linearization point: subsequent lease acquisition is denied.
2. Commit before waiting; never hold a SQLite write transaction while sleeping or making a network call.
3. Poll live lease rows until drained or a configured drain deadline is reached. Use bounded polling and a bounded total wait.
4. If leases drain, attempt provider revocation once, then delete the exact credential version and transition lifecycle to `disconnected` in a transaction.
5. If the drain deadline expires, do not claim in-flight requests were cancelled. Keep the lifecycle `revoking` (which continues to deny new dispatch), perform the documented local credential-removal policy, and return an explicit `drain_timed_out` / `remote_outcome_unknown` status. A separate reconciliation operation can finish cleanup after leases drain.
6. Remote revocation remains single-attempt unless the provider's revocation semantics explicitly make retries safe. A timeout after dispatch is ambiguous, not proof of failure.

## Lease expiry and process failure

A durable lease needs crash recovery, but a short fixed TTL is unsafe: it can expire while a slow request is still executing and permit disconnect to claim the connection is drained. The implementation must derive the lease horizon from a hard transport deadline and enforce that deadline across connection, TLS, request write, response headers, and body. Current pinned transports do not yet provide one end-to-end cancellable deadline for DNS and header acquisition.

Until end-to-end transport bounds exist, leases must not be silently expired merely to unblock disconnect. Use conservative lease horizons and explicit operator-visible stuck-lease recovery. If heartbeat renewal is added, it must be transactional and must not permit a disconnected generation to renew. A heartbeat is not proof that a remote side effect stopped.

## Reconnect and stale-generation fencing

A new authorization grant for the same account must increment the lifecycle generation. A stale MCP client holding an older generation must be rejected even if the same owner/provider/account tuple is reused. Credential store, refresh rotation, lease acquisition, and disconnect must all check/update generation consistently. Reconnect must not reactivate a generation while leases from an earlier generation remain live.

## Required implementation and regression tests

- Lease acquisition races with disconnect: exactly one wins the transaction; no lease can be created after `revoking` commits.
- Multiple processes/independent vault instances share lease visibility.
- Lease release occurs on successful response, transport exception, and malformed response.
- Failure to acquire a lease is recorded as pre-dispatch blocked, not outcome unknown.
- Disconnect waits for active leases, has a bounded drain deadline, and does not claim cancellation on timeout.
- A stale lease from generation N cannot dispatch after reconnect creates generation N+1.
- Refresh rotation cannot resurrect a revoking/disconnected generation.
- Credential deletion is fenced to the credential version observed when disconnect began.
- All protocol paths, including initialize and notifications, acquire leases.
- No token or secret appears in lifecycle/lease tables, logs, errors, or audit records.

## Integration decision

The coordinator belongs in `SQLiteOAuthCredentialVault` (or a dedicated lifecycle component backed by that exact vault database), with a narrow context-manager API injected into `MCPHTTPClient`. The MCP client should not know SQLite schema details. `OAuthDisconnectService` should call the same coordinator to begin revocation and drain leases before finalizing local deletion.

Do not implement this with a process-local mutex, a second database, an unsynchronized preflight check, or a lease TTL shorter than the maximum enforced transport lifetime. Those approaches leave the original race open.
