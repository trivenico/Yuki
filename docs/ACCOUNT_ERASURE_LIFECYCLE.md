# Account-wide erasure lifecycle

**Status:** design contract plus a durable stage ledger and seven narrowly composed local stages; not an account-deletion workflow.  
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
| Knowledge | Delete owner/workspace indexed source records, generations, chunks, lexical terms, generation inputs and access grants; retain source tombstones and preserve original workspace files | Zero owner-derived rows, pseudonymized scopes, foreign-key check and tombstone evidence; external vector stores require separate adapters |
| Credentials | Fence OAuth writes; attempt provider revocation while encrypted tokens remain available; only after every known grant has a confirmed redacted receipt, delete local OAuth tokens and connection metadata and persist owner tombstones | Per-account confirmed provider receipt, zero local credential/connection rows, and completed tombstones in both stores; ambiguous outcomes remain blocked and are never blindly retried |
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

## Implemented milestone: durable ledger and seven local stages

The account-erasure branch includes:

- core.account_erasure_ledger.AccountErasureLedger: owner-bound idempotent requests, immutable actor/policy snapshots, ordered stages, leases, explicit worker-fence proof for expired-lease reclaim, bounded reason codes and evidence-backed completion.
- BuiltInAuthService.disable_and_revoke_sessions_for_erasure(owner_id, request_id): disables local sign-in and revokes every unrevoked local session in one transaction, verifies zero unrevoked session rows remain, and emits a stable non-secret audit reference. It does not revoke external identity-provider sessions, device credentials or OAuth grants.
- core.account_erasure_coordinator.AccountErasureCoordinator: trusted worker composition for the first seven stages only. The session-revocation adapter verifies local sign-in disablement, zero remaining local sessions and a stable audit evidence reference. The active-work adapter writes a durable owner fence into the conversation store, rejects new conversation creation and generation leases, rejects further message/checkpoint/archive writes, prevents existing lease renewal, and waits until all existing generation leases and running-generation records are drained before completing the stage. Existing lease expiry is not treated as proof that a worker stopped. A fenced worker finalizes its generation as cancelled after releasing its lease.
- core.owner_memory_service.OwnerMemoryService: serializes every service-mediated owner memory read/write and erasure under a cross-process owner lock. The deletion method does not accept a caller-provided Boolean; it verifies the exact request ID against the injected trusted ConversationStore fence, preflights known files on every attempt, persists an owner erasure tombstone, revokes consent, deletes/verifies the OS keyring key, unlinks the known namespace files and verifies the namespace is absent. The tombstone blocks later service-mediated reads/writes and makes retries idempotent. This is logical namespace/key deletion, not guaranteed forensic overwriting of filesystem blocks; plaintext legacy-file remnants, filesystem snapshots and backups require separate retention and secure-storage controls.
- learning.service.OwnerLearningService: the learning stage requires the exact same durable owner work fence, serializes service-mediated consent/writes/aggregate reads, persists an owner tombstone before clearing both experience and preference ledgers, removes that owner's learning consent, verifies both ledgers empty, and blocks stale service instances from re-consenting or writing. It is a logical local-store deletion, not proof of backup, snapshot, WAL or remote dataset deletion.
- knowledge.erasure.KnowledgeCoreErasureService: the knowledge stage requires the same exact durable owner work fence and the verified Knowledge Core schema v4. It removes only the owner's indexed source rows, generations, activation pointers, chunks, lexical terms, generation inputs and access memberships/grants; preserves source-deletion tombstones; pseudonymizes retained scope metadata; verifies foreign keys and owner-derived records are gone; and blocks stale Knowledge Core authorization, management, retrieval and generation paths using the owner tombstone. Original workspace files are not unlinked. Knowledge authorization audit rows are retained for the separate logs_and_audit stage. This adapter covers one explicitly supplied Knowledge Core SQLite database, not undiscovered shards, external vector stores or remote indexes.
- core.oauth_erasure_service.OAuthErasureService: the credentials stage requires the exact durable owner work fence, requires both stores to be bound to the same ConversationStore before writes are enabled (unbound writes fail closed), then writes in-progress tombstones to both the local credential vault and connection registry before remote work and blocks new connection registration/removal and token storage/refresh/disconnect. It journals provider/account identifiers only as hashes, records redacted receipt references, and calls the trusted provider revoker at most once per account. An ambiguous, unsupported or failed outcome is retained as an operator-review state; the service never blindly retries it and does not delete local tokens until every account has a confirmed revocation receipt. It then deletes and verifies local credential and connection rows and completes both owner tombstones. No provider-specific revocation transport is included or enabled by default.
- core.conversation_store.ConversationStore: durable owner work-fence tombstone plus an account-erasure-only bulk conversation deletion primitive. After the matching fence is present and no leases/running generation records remain, it deletes all conversations for that owner in one SQLite transaction, verifies zero remaining conversations/messages/leases/generation runs, and preserves the fence tombstone. The adapter records counts and a stable non-secret evidence reference. Foreign-owner records are untouched.

The coordinator does not expose an HTTP endpoint, accept a worker identity from the caller, or start a background worker. The conversation stage only covers the conversation SQLite store and its declared foreign-key-owned history. The memory stage covers the local owner namespace, its OS keyring encryption key and the explicit consent record; it leaves a durable erasure tombstone so stale processes cannot recreate or consume memory. These stages do not erase provider-side user data, exports, WAL/backup copies, device credentials, API keys, encryption keys, logs or replicas. The Knowledge Core adapter covers only the supplied local SQLite database; external vector stores, remote indexes, WAL/backup copies and exports remain outstanding. OAuth credential/connection deletion is implemented as a local adapter, but no provider-specific revocation transport is registered; device credentials, API keys, encryption keys, exports, logs, backups and replicas remain unimplemented and unregistered. If a generation is still active, the fence stage reports a draining state and remains retryable; a trusted supervisor must resolve abandoned/stale leases rather than relying on lease expiry alone.

## Remaining implementation blockers

- Authenticated request/status API and live-account reauthorization.
- Trusted process supervisor / worker-fence adapter for abandoned generation leases and crash-recovery composition.
- Provider-specific OAuth revocation transport and trusted hosted composition; the credentials stage must remain blocked when no provider revoker is configured or an outcome is ambiguous. Device-credential, API-key, encryption-key, export, log, backup and replica adapters remain outstanding. Knowledge Core deletion covers one supplied SQLite database only, and memory/learning deletion covers their local namespaces/ledgers and consent/keyring state. WAL files, snapshots, exports, remote datasets, backups and replicas remain outstanding.
- Account-wide deletion tombstones, backup expiry, restore-time replay, signed completion receipts and privacy/security review.
- Production activation. The feature must remain unreachable from user-facing account deletion until these controls exist.

## Acceptance criteria

- Cross-owner deletion attempts cannot reveal whether another owner's resources exist.
- Concurrent requests for the same owner are serialized and idempotent.
- A crash at each stage can be recovered without claiming completion early.
- Revocation happens before data erasure and blocks new work.
- All supported stores, indexes, exports and replicas are covered by inventory-backed tests.
- Backup expiry and restore-time tombstone replay are demonstrated operationally.
- The final receipt contains no secrets or user content and lists any policy-retained artifacts.
- The feature stays disabled until exact-head CI, cross-platform tests and independent review pass.
