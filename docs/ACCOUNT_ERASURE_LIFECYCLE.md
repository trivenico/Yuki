# Account-wide erasure lifecycle

**Status:** design contract plus an initial durable stage-ledger primitive; not an executable deletion workflow.  
**Release impact:** account deletion remains unavailable until every required adapter, authenticated API, recovery supervisor, backup lifecycle and acceptance test is implemented.

## Why this is separate from conversation deletion

The authenticated conversation DELETE endpoint removes one owner's conversation row and its linked relational history after checking active generation leases. It does not erase the owner's other data, external credentials, exports, logs, SQLite sidecars, or backups. The learning subsystem has a separate owner deletion primitive. These operations must not be presented as account-wide erasure.

## Required stage contract

An account-erasure request must be authenticated, re-authorized against the live account, and bound to a server-derived immutable owner identifier. A caller must never be allowed to choose another owner identifier in the request body.

| Stage | Required operation | Completion evidence |
|---|---|---|
| Request and identity | Create an idempotent request; freeze owner identity and policy version; reject disabled/unknown identity consistently | Durable request ID, authenticated actor audit, policy revision |
| Session revocation | Revoke all sessions, refresh tokens, device sessions and outstanding authorization grants | Revocation counts and post-revocation authentication denial |
| Active work fence | Stop accepting new owner work; cancel or drain active generations/jobs; invalidate stale leases safely | No active owner lease; supervised recovery evidence for stale leases |
| Conversations | Delete all owner conversations and dependent history under transactional owner checks | Zero owner conversation rows and dependent-row audit |
| Memory | Delete owner-scoped short/long-term memory, embeddings, summaries, indexes and caches | Store-specific zero-row/zero-vector verification |
| Learning | Revoke local-learning and model-training consent first; erase experience and preference ledgers | Consent revoked and owner learning stores empty |
| Knowledge | Delete owner/workspace source records, generated indexes, chunks, embeddings and derived artifacts | Workspace membership/source audit plus index and artifact verification |
| Credentials | Delete local OAuth tokens, device credentials, API-key references and connection metadata; revoke remote grants where supported | Local vault verification and provider revocation receipt or explicit pending state |
| Encryption keys | Revoke or destroy owner-scoped data-encryption keys where the key model supports cryptographic erasure | Key lifecycle audit and proof encrypted data is no longer decryptable |
| User exports | Revoke active export links and delete retained export artifacts | Export inventory empty and link access denied |
| Logs and audit | Apply the documented retention/legal-hold policy; redact or pseudonymize identifiers where required without destroying required security evidence | Retention policy result and auditable exceptions |
| Backups and replicas | Schedule deletion/expiry across snapshots, replicas, WAL/journal sidecars and off-site backups; restore procedures must replay erasure tombstones | Backup inventory, expiry deadline, restore-time tombstone replay evidence |
| Final verification | Re-run all store-specific owner checks and produce a signed, redacted completion record | Every mandatory stage completed; no unverified stage |

## Coordinator invariants

1. **Durable and idempotent:** one request ID per owner/request; retries must not duplicate side effects or erase a newly recreated account.
2. **Owner-bound:** all adapters receive the frozen server-derived owner identity and independently enforce ownership.
3. **Fenced:** new work is blocked before data deletion; active work must be drained or safely cancelled.
4. **Stage ledger:** each stage records status, timestamps, attempt count, adapter version, and a non-secret evidence reference. Never store access tokens or raw user content in the ledger.
5. **Crash recovery:** a supervisor may reclaim an expired stage lease only after proving the prior worker no longer owns the lease. Lease expiry alone is not proof that a worker stopped.
6. **Truthful status:** the API may report accepted, in progress, partially blocked, completed, or failed. It must never report completed while any mandatory stage is pending, running, failed, or unverified.
7. **No unsafe compensation:** deletion is not rolled back if a later stage fails. The coordinator resumes forward, reports the incomplete stages, and raises an operator alert.
8. **No hidden side effects:** remote OAuth revocation, backup expiry, notification, scheduling and worker startup are explicit adapter capabilities, not assumed from a local database delete.
9. **Retention exceptions:** legal holds and security/audit retention must be represented as explicit policy outcomes and disclosed; they must not be silently labelled erased.
10. **Least privilege:** each adapter receives only its subsystem-scoped deletion capability. The coordinator itself must not receive unrestricted filesystem or cloud credentials.

## Required implementation sequence

1. Inventory every persistent store, table, vector index, file tree, cache, credential vault, export location, replica and backup class on the active runtime branch.
2. Add owner-scoped deletion primitives to each store with transaction, lease and cross-owner isolation tests.
3. Define typed adapter protocols and an append-only durable stage ledger with lease fencing and restart recovery.
4. Add an authenticated request/status API. Derive owner identity from the authenticated principal; do not accept owner IDs from clients.
5. Add integration tests that inject failures after every stage, restart the coordinator, and prove retries converge without crossing owner boundaries.
6. Add backup/restore tests proving deletion tombstones are replayed before restored data is served.
7. Obtain independent privacy/security review before enabling the endpoint in any deployment.

## Initial implementation milestone — durable stage ledger

The existing account-erasure branch now includes `core.account_erasure_ledger.AccountErasureLedger` and focused tests. This is a control-plane primitive only; it performs no deletion side effects and is not composed into the application runtime.

Implemented ledger behavior:

- Creates owner-bound requests with a unique per-owner idempotency key and freezes the actor and policy-version snapshot.
- Adds `BuiltInAuthService.disable_and_revoke_sessions_for_erasure(owner_id, request_id)` as the first narrow local-store primitive: it disables local sign-in and revokes every unrevoked local session in one transaction, verifies zero unrevoked session rows remain, records a stable non-secret audit evidence reference per erasure request, is idempotent, and leaves other owners' sessions untouched. It does not revoke external identity-provider sessions, device credentials or OAuth grants.
- Persists the ordered mandatory stages from session revocation through final verification.
- Allows a worker to claim only the next stage after all prior stages are completed.
- Requires the current worker identity, lease token, adapter version and a non-secret evidence reference to complete a stage.
- Records bounded failure/blocked reason codes; prior completed stages are never rolled back.
- Does not steal an expired running lease. Reclaim requires an injected trusted supervisor callback that proves the previous worker stopped; the row and old lease token are rechecked transactionally after that proof.
- Marks the request completed only when every mandatory stage is completed with evidence.

Not implemented by this milestone:

- Authenticated request/status API or live-account reauthorization.
- Trusted process supervisor / worker-fence adapter; the callback is an explicit trust boundary and is not yet composed.
- Active-work, conversation, memory, learning, Knowledge Core, credential, key, export, log, backup or replica deletion adapters. The local authentication service now exposes a session-revocation primitive, but it is not yet wired to an account-erasure stage adapter or API.
- Account-wide deletion tombstones, backup expiry, restore-time replay, signed completion receipts or privacy/security review.
- Production activation. The ledger must remain unreachable from user-facing account deletion until these controls exist.

The ledger's evidence references and reason codes are metadata only. Adapters must never place tokens, prompts, file contents or other user data in the stage ledger.

## Current known implementation boundaries

- PR #1597 adds owner-scoped deletion of one conversation and refuses deletion while an active generation lease exists. It is not account-wide erasure.
- PR #1595 adds owner-scoped learning-ledger deletion and consent revocation. It does not delete conversations, memories, credentials, keys, exports or backups.
- The current Knowledge Core foundation is not fully wired into hosted runtime authorization and workspace lifecycle.
- OAuth credential and connection-registry lifecycle protections exist in the active integration lineage, but an account-wide adapter and remote grant revocation workflow have not been demonstrated.
- No authenticated account-erasure API or executable orchestration coordinator is implemented. The new ledger is a persistence primitive only; no deletion adapters, backup purge workflow, or account-wide completion proof exists.

## Acceptance criteria

- Cross-owner deletion attempts cannot reveal whether another owner's resources exist.
- Concurrent requests for the same owner are serialized and idempotent.
- A crash at each stage can be recovered without claiming completion early.
- Revocation happens before data erasure and blocks new work.
- All supported stores, indexes, exports and replicas are covered by inventory-backed tests.
- Backup expiry and restore-time tombstone replay are demonstrated operationally.
- The final receipt contains no secrets or user content and lists any policy-retained artifacts.
- The feature stays disabled until exact-head CI, cross-platform tests and independent review pass.
