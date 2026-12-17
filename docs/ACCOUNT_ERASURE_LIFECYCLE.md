# Account-wide erasure lifecycle

**Status:** durable stage ledger, authenticated request/status API wrapper, nine narrowly composed local data stages, and four evidence-gated derived-storage checkpoints. This is not an end-to-end account-deletion workflow.  
**Release impact:** account deletion remains unavailable until every required adapter, authenticated API, recovery supervisor, backup lifecycle and acceptance test is implemented.

## Private single-owner deployment boundary

The local launcher is a private, single-owner installation. It enables
`single_owner_mode` in the built-in authentication service, permits only the
one-time initial administrator bootstrap, rejects all subsequent account
signup, and fails closed if an existing authentication database contains more
than one account (including disabled accounts). The launcher does not expose
public signup or multi-user onboarding. Windows and OCI are enrolled devices
under this same owner identity; device pairing and device revocation remain
separate from human account creation.

This is an application-level private deployment policy, not a reason to weaken
authentication, session revocation, owner isolation, or device authorization.
A legacy multi-account workspace must be reconciled deliberately; it must not
be silently truncated or automatically merge identities.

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
| Device credentials | Permanently fence new pairing; invalidate outstanding pairing challenges; revoke every owner-paired device token and capability grant; cancel queued device tasks and mark active task outcomes unknown; cancel inference jobs | Owner tombstone, zero active paired devices/grants, no pending challenges, all device task leases invalidated, and revoked device credentials rejected |
| Encryption keys | Preserve OAuth key IDs before credential deletion; destroy only keys the host cipher explicitly exposes as owner-scoped, then verify destruction. Owner-memory OS keyring deletion is performed in the memory stage. | Per-owner key inventory, provider-confirmed destruction receipts, zero pending key references; shared HMAC/global keys are never destroyed by owner erasure |
| User exports | Revoke active export links and delete retained export artifacts | Export inventory empty and link access denied |
| Logs and audit | Apply the documented retention/legal-hold policy; redact or pseudonymize identifiers where required without destroying required security evidence | Retention policy result and auditable exceptions |
| Backups and replicas | Schedule deletion/expiry across snapshots, replicas, WAL/journal sidecars and off-site backups; restore procedures must replay erasure tombstones | Backup inventory, expiry deadline, restore-time tombstone replay evidence |
| Final verification | Re-run all store-specific owner checks and produce a signed, redacted completion record | Every mandatory stage completed; no unverified stage |

## Request and post-revocation status access

The local authenticated intake requires an explicit confirmation, a stable
idempotency key, and a client-generated high-entropy recovery token (at least
32 printable ASCII characters). The client must generate and retain this token
securely before submitting the request. The server stores only its SHA-256
digest; it is never returned by the API or included in status responses.
Because intake immediately disables the owner and revokes every local session,
the token is the only API credential accepted for subsequent status reads:
send it in the `X-Yuki-Erasure-Recovery` header to
`GET /v1/account/erasure/status`. A wrong or missing token receives the same
generic authentication failure. Replaying an idempotency key with a different
recovery-token digest is rejected. Losing the client-held token means the
owner cannot recover status through this endpoint; trusted local operator
recovery remains necessary.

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

## Implemented milestone: durable ledger, nine local data stages and four evidence-gated derived-storage stages

The account-erasure branch includes:

- core.account_erasure_ledger.AccountErasureLedger: owner-bound idempotent requests, immutable actor/policy snapshots, ordered stages, leases, explicit worker-fence proof for expired-lease reclaim, bounded reason codes and evidence-backed completion.
- BuiltInAuthService.disable_and_revoke_sessions_for_erasure(owner_id, request_id): disables local sign-in and revokes every unrevoked local session in one transaction, verifies zero unrevoked session rows remain, and emits a stable non-secret audit reference. It does not revoke external identity-provider sessions, device credentials or OAuth grants.
- core.erasure_artifact_registry.ErasureArtifactRegistry: every expected
  destination must be declared from trusted deployment configuration before
  inventory is accepted; every category selected for a stage must have at
  least one required expected destination, and every expected destination must
  have a complete inventory and current writer-fence proof. A backup inventory
  cannot stand in for a missing log, export, replica, snapshot, WAL or journal
  inventory. Missing categories are returned explicitly and prevent sealing.
  All discovered artifacts are mandatory, and unconfigured destinations or
  optional artifacts fail closed. Inventory scans and deletion receipts require
  injected trusted verifiers. Only digests—not raw paths, object names, URLs or receipt bodies—
  are persisted. Already-verified deletion receipts replay idempotently even
  when the remote provider is temporarily unavailable. This is an evidence
  registry, not a cloud deletion adapter: OCI object storage, off-site backup,
  export and log providers still need concrete authenticated inventory/delete
  integrations and verified deployment configuration. Before a derived-storage
  stage completes, its category inventory is atomically sealed in the registry:
  later destinations and artifacts cannot be appended or rewritten. Completed
  stage replays re-check the external destination writer-fence status and inventory
  evidence; a revoked/invalidated fence is surfaced as blocked rather than
  reported as a healthy replay. The destination adapter must keep its writer
  fence durable until the underlying destination is permanently retired or the
  account-erasure lifecycle is otherwise safely closed; the registry seal alone
  cannot stop an external storage writer.
- core.account_erasure_coordinator.AccountErasureCoordinator: trusted, explicitly invoked composition for the implemented local data stages; derived-storage checkpoints require separately supplied inventory and receipt verifiers. The session-revocation adapter verifies local sign-in disablement, zero remaining local sessions and a stable audit evidence reference. The active-work adapter writes a durable owner fence into the conversation store, rejects new conversation creation and generation leases, rejects further message/checkpoint/archive writes, prevents existing lease renewal, and waits until all existing generation leases and running-generation records are drained before completing the stage. Existing lease expiry is not treated as proof that a worker stopped. A fenced worker finalizes its generation as cancelled after releasing its lease.
- core.owner_memory_service.OwnerMemoryService: serializes every service-mediated owner memory read/write and erasure under a cross-process owner lock. The deletion method does not accept a caller-provided Boolean; it verifies the exact request ID against the injected trusted ConversationStore fence, preflights known files on every attempt, persists an owner erasure tombstone, revokes consent, deletes/verifies the OS keyring key, unlinks the known namespace files and verifies the namespace is absent. The tombstone blocks later service-mediated reads/writes and makes retries idempotent. This is logical namespace/key deletion, not guaranteed forensic overwriting of filesystem blocks; plaintext legacy-file remnants, filesystem snapshots and backups require separate retention and secure-storage controls.
- learning.service.OwnerLearningService: the learning stage requires the exact same durable owner work fence, serializes service-mediated consent/writes/aggregate reads, persists an owner tombstone before clearing both experience and preference ledgers, removes that owner's learning consent, verifies both ledgers empty, and blocks stale service instances from re-consenting or writing. It is a logical local-store deletion, not proof of backup, snapshot, WAL or remote dataset deletion.
- knowledge.erasure.KnowledgeCoreErasureService: the knowledge stage requires the same exact durable owner work fence and the verified Knowledge Core schema v4. It removes only the owner's indexed source rows, generations, activation pointers, chunks, lexical terms, generation inputs and access memberships/grants; preserves source-deletion tombstones; pseudonymizes retained scope metadata; verifies foreign keys and owner-derived records are gone; and blocks stale Knowledge Core authorization, management, retrieval and generation paths using the owner tombstone. Original workspace files are not unlinked. Knowledge authorization audit rows are retained for the separate logs_and_audit stage. This adapter covers one explicitly supplied Knowledge Core SQLite database, not undiscovered shards, external vector stores or remote indexes.
- core.oauth_erasure_service.OAuthErasureService: the credentials stage requires the exact durable owner work fence, requires both stores to be bound to the same ConversationStore before writes are enabled (unbound writes fail closed), then writes in-progress tombstones to both the local credential vault and connection registry before remote work and blocks new connection registration/removal and token storage/refresh/disconnect. It journals provider/account identifiers only as hashes, records redacted receipt references, and calls the trusted provider revoker at most once per account. An ambiguous, unsupported or failed outcome is retained as an operator-review state; the service never blindly retries it and does not delete local tokens until every account has a confirmed revocation receipt. It then deletes and verifies local credential and connection rows and completes both owner tombstones. No provider-specific revocation transport is included or enabled by default.

- core.oauth_credential_vault.SQLiteOAuthCredentialVault: captures non-secret OAuth AEAD key identifiers in an owner/request-scoped durable inventory before credential rows are deleted. The later encryption_keys stage invokes only the explicit host-cipher `is_owner_scoped_key(owner_id, key_id)`, `destroy_owner_key(owner_id, key_id, request_id)` and `is_owner_key_destroyed(owner_id, key_id, request_id)` contract; shared, absent or unverified owner-scoped keys block the stage. Empty inventories complete without invoking a provider. Shared HMAC keys and provider-global keys are deliberately not destroyed. This is a host-provider integration point, not proof that the currently configured production cipher supports per-owner key destruction.
- core.erasure_artifact_registry.ErasureArtifactRegistry: owner/request-scoped inventory for exports, logs, backups, snapshots, replicas, WAL and journal artifacts. Trusted deployment configuration declares the expected destinations before scanners report complete inventories. Raw object paths and URLs are stored only as SHA-256 digests. Injected inventory and deletion-receipt verifiers must authenticate each provider receipt before it is accepted; receipts are bound to owner, request, destination and artifact digest. Legal holds carry an explicit retention deadline and remain pending until expiry and verified deletion. Missing destinations, incomplete scans, missing receipts and expired-but-not-deleted holds prevent verification. All writes require the matching ConversationStore work fence. This is an evidence ledger, not a cloud deletion transport; provider adapters still need to enumerate and delete real objects and supply cryptographically verifiable evidence. No production verifier or cloud deletion transport is registered by this change.
- AccountErasureCoordinator now exposes exports, logs_and_audit, backups_and_replicas and final_verification checkpoints. These stages remain pending until the registry has a complete expected-destination inventory and verified deletion receipts for every required artifact. No empty registry can report success. No storage provider is silently assumed or automatically deleted.
- core.device_pairing.DevicePairingService: the device-credentials stage writes an owner/request tombstone under an immediate transaction, deletes pending pairing challenges, revokes all owner-paired device credentials, cancels queued device tasks and inference jobs, fences running device-task leases as outcome-unknown, and revokes active capability grants with append-only audit events. Pairing challenge creation and challenge consumption both reject owners with an erasure tombstone. Replays for the same request are idempotent; conflicting request IDs are rejected. This adapter covers the paired-device SQLite database only and does not remotely wipe a Windows device or erase unrelated OS credentials.
- core.conversation_store.ConversationStore: durable owner work-fence tombstone plus an account-erasure-only bulk conversation deletion primitive. After the matching fence is present and no leases/running generation records remain, it deletes all conversations for that owner in one SQLite transaction, verifies zero remaining conversations/messages/leases/generation runs, and preserves the fence tombstone. The adapter records counts and a stable non-secret evidence reference. Foreign-owner records are untouched.

The coordinator itself does not expose an HTTP endpoint, accept a worker identity from the caller, or start a background worker. The separate AuthenticatedAccountErasureAPI provides owner-bound request/status endpoints and performs only request intake plus local session revocation; api.runtime composes that wrapper only when an AccountErasureLedger is explicitly supplied. This optional composition is not a deployed production erasure service or an automatic multi-stage worker. The conversation stage only covers the conversation SQLite store and its declared foreign-key-owned history. The memory stage covers the local owner namespace, its OS keyring encryption key and the explicit consent record; it leaves a durable erasure tombstone so stale processes cannot recreate or consume memory. These stages do not erase provider-side user data, exports, WAL/backup copies, API keys, logs or replicas. Paired-device control-plane credentials are handled by the device_credentials stage, and OAuth key references are handled by the fail-closed encryption_keys stage. The Knowledge Core adapter covers only the supplied local SQLite database; external vector stores, remote indexes, WAL/backup copies and exports remain outstanding. OAuth credential/connection deletion is implemented behind a provider revocation adapter, but no provider-specific revocation transport is registered; API keys, exports, logs, backups and replicas remain unimplemented and unregistered. The encryption_keys stage inventories OAuth key IDs and requires an explicit owner-scope attestation plus provider-confirmed destruction; production destruction remains unavailable until the host cipher implements that contract. Device credential erasure now covers the paired-device database and its device-task/capability tables only; it does not remotely wipe enrolled devices or erase local OS credentials. If a generation is still active, the fence stage reports a draining state and remains retryable; a trusted supervisor must resolve abandoned/stale leases rather than relying on lease expiry alone.

## Remaining implementation blockers

- Production activation and host composition of the authenticated API, durable ledger, trusted stage worker and crash-recovery supervisor; the API wrapper and optional runtime composition exist, but do not provide the missing multi-stage worker or deployment controls.
- Trusted process supervisor / worker-fence adapter for abandoned generation leases and crash-recovery composition.
- Provider-specific OAuth revocation transport and trusted hosted composition; the credentials stage must remain blocked when no provider revoker is configured or an outcome is ambiguous. API-key and provider-specific export, log, backup and replica scanners/deletion transports remain outstanding. The evidence registry and coordinator checkpoints are implemented, but they cannot complete until each configured destination is declared, scanned and supplied with provider-confirmed deletion receipts. The encryption-key stage now has a fail-closed owner-key inventory/provider contract; production key destruction remains blocked until the configured host cipher implements and verifies owner-scoped destruction. Device erasure is limited to the paired-device control-plane database; local device data and OS credential stores are not remotely erased. Knowledge Core deletion covers one supplied SQLite database only, and memory/learning deletion covers their local namespaces/ledgers and consent/keyring state. WAL files, snapshots, exports, remote datasets, backups and replicas require registered destination scanners and provider deletion transports; the evidence registry does not perform those deletions itself.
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


## Authenticated request intake API

The ASGI runtime can mount `AuthenticatedAccountErasureAPI` when supplied
with the canonical `AccountErasureLedger`. The web launcher leaves this
feature disabled by default. For isolated development/testing only, set
`YUKI_ENABLE_ACCOUNT_ERASURE_INTAKE=true` in a non-production environment;
strict/production mode explicitly refuses this flag until every deletion
stage and destination adapter is independently verified. When enabled, the
launcher creates the ledger in its private workspace and composes these
owner-authenticated routes:

- `POST /v1/account/erasure` requires an authenticated session, exactly
  `confirm: true` and an idempotency key. The owner and actor are derived
  exclusively from the authenticated session; request-supplied owner IDs are
  rejected.
- `GET /v1/account/erasure/status` returns only the authenticated owner's
  bounded request summaries and tombstone state.

When explicitly enabled in development/testing, request intake immediately
executes and verifies the first local stage: disable local sign-in and revoke
every local session. It records the stage receipt before returning HTTP 202.
The response explicitly says deletion is not complete. Other stages are not
automatically run by this API; absent provider/storage/device adapters remain
pending or blocked. This is not a production account-deletion feature. If intake crashes
after the auth-side revocation but before its ledger receipt, the stage may
require operator recovery and the endpoint fails closed rather than claiming
success.

The web launcher ledger is the authority for that deployment workspace. This
does not yet make the Windows desktop's separate local authentication database
or local backup UI cloud-backed. Desktop account erasure/backup remains blocked
until a separately authenticated cloud session and control-plane client are
composed; never point the desktop at a second local ledger and treat it as the
cloud account's source of truth.


### Destination write-fence lifetime verification

A destination is not considered inventoried merely because a write-freeze receipt
was valid when its scan began. The artifact registry now requires two distinct
trusted checks: the initial `destination_fence_verifier` validates the supplied
fence evidence, and `destination_fence_status_verifier` re-checks the persisted
fence-evidence digest against the live provider state every time a summary is
computed. The status verifier receives owner, erasure request, destination,
category and the evidence digest; it must return the literal boolean `True`.
Exceptions, timeouts, missing fences and provider unavailability fail closed and
leave that destination incomplete. Provider adapters must keep the destination
write freeze in force until the erasure workflow is conclusively finalized;
the registry does not acquire, renew or release provider locks itself. A provider
that cannot prove a still-active freeze cannot satisfy final verification.


### Required provider-side fence adapter contract

A production destination adapter must provide more than a signed freeze receipt. Its fence must be enforced by the destination provider (or by a trusted gateway through which every write is forced), be bound to the exact owner, erasure request, destination and artifact category, and carry a unique monotonic generation that cannot be reused after release or replacement. The adapter must retain durable evidence of that generation and expose authoritative status readback. `destination_fence_status_verifier` may return literal `True` only when the exact generation remains active and provider-side writes are still denied; expired, superseded, replayed, released, unavailable or ambiguous states must return `False` or raise. Fence release is permitted only after the erasure lifecycle reaches a separately verified terminal state and must itself be auditable. A lease in Yuki's SQLite registry, a callback that merely checks a previously signed receipt, or a deployment promise does not stop a remote writer. If the provider cannot enforce and prove this contract, do not register it as a verified destination; keep the erasure stage blocked. The registry's repeated status checks reduce stale-evidence acceptance but cannot eliminate the race between a remote provider changing state and a later readback, so the adapter must rely on provider-enforced fencing semantics rather than readback alone.
