# Owner-scoped OAuth erasure adapters

**Status:** local credential/connection storage plus a fenced erasure adapter; no provider-specific revocation transport is registered and this is not a complete account deletion workflow.

## Credential vault

`SQLiteOAuthCredentialVault.delete_owner(owner_id=...)` removes every encrypted credential row for the validated owner in one SQLite `BEGIN IMMEDIATE` transaction. It returns the number of deleted rows and is idempotent. SQL predicates are always owner-scoped.

## Connection registry

`SQLiteOAuthConnectionRegistry.delete_owner(owner_id=...)` removes every non-secret connection metadata row for the validated owner in one SQLite `BEGIN IMMEDIATE` transaction. It returns the number of deleted rows and is idempotent.

## Remote OAuth revocation ordering

Local row deletion does **not** revoke a provider's remote grant. Where a provider supports revocation, the account-erasure coordinator must:

1. Fence owner activity and prevent new OAuth refresh/use.
2. Enumerate the owner's connected accounts from the local registry.
3. Attempt provider revocation through the configured, pinned revocation transport while the encrypted credential is still available.
4. Record a redacted receipt or explicit pending/failed status for each remote attempt.
5. Delete local credential rows and registry metadata.
6. Verify no local rows remain for the owner.

Do not claim remote revocation succeeded merely because local credentials were deleted. An unavailable or ambiguous provider response remains an explicit incomplete/pending outcome according to provider policy. Do not retry ambiguous remote revocation blindly.

## Boundaries

The registry and vault must be bound to the same `ConversationStore` before any write is permitted; an unbound write fails closed. `OAuthErasureService` binds both stores to its exact owner work-fence store and composes them with a trusted provider-revocation callback. It persists a hashed per-account attempt before calling the provider. Only a confirmed response with a redacted `oauth-revocation:` receipt permits local credential deletion. Ambiguous, unsupported, failed or interrupted attempts are not automatically retried; they require operator reconciliation. Both stores bind to the exact shared `ConversationStore` work-fence instance. Connection registration, token storage and refresh run inside `owner_work_write_guard`, which holds an IMMEDIATE transaction on the conversation database while the bounded local OAuth transaction commits. A concurrent erasure fence therefore either waits for the in-flight write to finish or commits first and rejects the write. This closes the crash window between persisting the two independent SQLite tombstones. The local tombstones then preserve the block after the provider-revocation stage starts, while reads needed for provider revocation remain available.

No provider-specific revocation transport is registered by this PR. Without a configured callback, accounts remain locally stored and the account-erasure credentials stage remains incomplete. These methods do not delete OAuth client registrations, API keys stored outside this vault, provider-side user data, session tokens, encryption keys, memory, learning, conversations, Knowledge Core data, exports, logs, replicas or backups. They do not provide authenticated API endpoints or run autonomously; the future hosted composition must derive owner identity from the authenticated principal and inject the trusted revocation transport only after the owner work fence is active.

## Acceptance

- Cross-owner records remain untouched.
- Repeated deletion returns zero after the first successful deletion.
- Database transaction failure rolls back.
- Exact-head tests pass and independent security review approves before production use.
