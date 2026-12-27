# Owner-scoped OAuth erasure adapters

**Status:** local storage primitives only; this is not an account-deletion workflow and does not establish production readiness.

## Credential vault

`SQLiteOAuthCredentialVault.delete_owner(owner_id=...)` removes every locally stored encrypted credential row for the validated owner in one SQLite `BEGIN IMMEDIATE` transaction. It returns the deleted-row count and is repeatable: after successful deletion, another call returns zero. The SQL predicate is owner-scoped and cleanup is guarded by the shared owner-erasure fence.

## Connection registry

`SQLiteOAuthConnectionRegistry.delete_owner(owner_id=...)` removes every non-secret connection-metadata row for the validated owner in one SQLite `BEGIN IMMEDIATE` transaction. It returns the deleted-row count and is repeatable. The SQL predicate is owner-scoped and cleanup is guarded by the shared owner-erasure fence.

## Required remote OAuth revocation ordering

Deleting local rows does **not** revoke a provider-side grant. Where a provider supports revocation, an account-erasure coordinator must:

1. Establish the owner-erasure tombstone and fence active work, refreshes and new credential use.
2. Enumerate the owner's connected accounts from the owner-scoped registry.
3. Attempt provider revocation through a configured, pinned revocation transport while the encrypted credential remains available.
4. Persist a redacted receipt or explicit pending/failed state for each provider attempt.
5. Delete local credential rows and connection metadata only after the required remote attempts have been recorded.
6. Verify that no local rows remain for the owner.

Never report remote revocation as successful merely because local credentials were deleted. An unavailable or ambiguous provider response must remain explicitly incomplete/pending under provider policy. Do not blindly replay an ambiguous remote mutation.

## Boundaries

These two adapters do not, by themselves, delete OAuth client registrations, API keys stored elsewhere, provider-side user data, remote grants, session tokens, encryption keys, memory, learning, conversations, Knowledge Core data, exports, logs, replicas or backups. They do not expose an authenticated deletion API, enumerate owners, coordinate provider revocation, or prove that all in-flight OAuth refreshes have stopped. The coordinator must derive owner identity from the authenticated principal and own the complete ordered lifecycle.

## Acceptance requirements

- Cross-owner records remain untouched.
- Repeated deletion returns zero after the first successful deletion.
- Transaction failures roll back without reporting deletion success.
- Concurrent owner operations are fenced against cleanup.
- Provider revocation outcomes remain distinct from local deletion outcomes.
- Exact-current-main tests, restart/fault-injection checks and independent security review pass before production use.
