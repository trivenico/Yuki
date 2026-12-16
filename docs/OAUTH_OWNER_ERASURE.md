# Owner-scoped OAuth erasure adapters

**Status:** local storage primitives only; not an account deletion workflow.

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

These methods do not delete OAuth client registrations, API keys stored outside this vault, provider-side user data, remote grants, session tokens, encryption keys, memory, learning, conversations, Knowledge Core data, exports, logs, replicas or backups. They do not provide authenticated API endpoints or enforce the active-work fence themselves. The future coordinator must derive owner identity from the authenticated principal and call these adapters only after fencing and remote-revocation handling.

## Acceptance

- Cross-owner records remain untouched.
- Repeated deletion returns zero after the first successful deletion.
- Database transaction failure rolls back.
- Exact-head tests pass and independent security review approves before production use.
