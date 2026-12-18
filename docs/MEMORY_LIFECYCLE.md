The encrypted owner-memory service now accepts an optional
`operation_coordinator`. When supplied, its CRUD, consent reads/writes,
correction/deletion, conflict reads, and lazy context reads acquire a lease and
perform the local resource operation inside `protect(lease)`. The context
adapter rechecks consent on every retrieval rather than caching the consent
decision at construction time. A coordinator-free service remains compatible
for non-production/test use; this optional constructor parameter is not yet
wired by the production runtime, so it does not activate a production fence.

Important boundary: a context read currently releases its lease when retrieval
returns. That does not hold consent withdrawal until the downstream model
request has finished using the retrieved context. The conversation runtime
must eventually carry one context-use lease through model dispatch (and release
it only after dispatch/cancellation completes) before consent withdrawal can
claim to drain all in-flight context use. The current integration also does not
make filesystem mutations atomic with PostgreSQL transactions in the general
case; it serializes the operation against fencing while the resource operation
runs. Key destruction and owner erasure still require a dedicated fenced,
retryable workflow and durable audit receipts.

The context adapter also exposes `context_snapshot()`. It reads the consent
flag, ranked entries and contradiction metadata inside one owner-operation
lease and one protected resource transaction. The memory-context builder uses
this atomic snapshot when available, preventing a consent toggle or memory
write from interleaving between separate consent, entry and conflict reads.
This snapshot protects retrieval consistency only; the lease still ends before
model dispatch. It is not evidence that consent withdrawal drains an already
running model request.

## Consent withdrawal is not owner erasure fencing

The PostgreSQL owner-operation coordinator's `begin_fence()` transition is a
terminal lifecycle fence: it advances the owner generation and closes new
admission. It must not be used as a temporary lock for an ordinary memory
consent toggle. The current coordinator has no safe reopen transition, and
reopening an erased or terminally fenced owner would undermine its lifecycle
guarantees.

A correct consent-withdrawal drain requires a separate, reversible
context-admission mechanism. It must atomically stop new context-use scopes,
wait for existing scopes to finish or be cancelled, persist consent=false,
and then reopen context admission only after the consent state is confirmed.
It must remain distinct from general owner CRUD admission so that withdrawing
model-context consent does not disable explicit memory listing, correction,
or deletion. A process-local lock is insufficient for multiple API workers;
the gate and drain state must be durable and coordinated across workers.

Until that protocol exists, the current consent endpoint only changes the
stored preference; it does not promise to cancel or drain model requests that
already retrieved memory. Do not describe consent withdrawal as immediate
revocation of in-flight context use.

# Memory correction and lifecycle contract

Owner memory has no implicit time-to-live: an old fact is not silently deleted
because it was not recently retrieved. Owners can explicitly correct or delete
entries. A correction preserves the original creation timestamp, records the
previous text with a correction timestamp, sets `updated_at`, and marks
provenance as `owner_corrected`. Correction history is bounded to the most
recent 20 changes per entry.

Confidence is optional owner-supplied metadata in the inclusive range 0..1;
it is not an automatically inferred probability. Updates validate all fields
before writing, and a missing memory ID is a no-op returning `None`.

Deletion remains explicit. Any future expiry policy must be separately
configurable, visible to the owner, and must not override legal holds or
backup/replica deletion obligations. Retrieval freshness may influence ranking,
but must never rewrite the underlying fact or claim truth.

## Structured contradiction detection

`core.memory_conflicts.detect_memory_conflicts` compares explicitly structured
claims using normalized subject + predicate keys. Different normalized values
are surfaced as unresolved conflicts. It deliberately does not infer claims
from prose, decide which value is true, rank by recency/confidence, mutate
memory, or discard either source. The owner-facing resolution workflow must
retain both claim IDs and record an explicit owner decision before any
supersession occurs. This detector is a conservative primitive, not a complete
natural-language contradiction engine.


### Contradiction detector resource and metadata bounds

The structured contradiction detector also bounds its output (10,000 pairs by
default, configurable up to 100,000). It preflights pair cardinality before
allocating result records and rejects oversized conflict sets rather than
returning a truncated or partial answer. Optional provenance and timestamps
must be bounded strings; optional confidence must be a finite number in the
inclusive range 0–1. Confidence is metadata only and never selects a winning
claim. These checks protect the detector primitive; callers must still bound
and authorize upstream claim extraction and persistence.


## Owner-confirmed conflict decisions

`core.memory_conflict_resolution.build_resolution_record` validates an
explicit owner decision against the exact two claim IDs previously reviewed.
Supported decisions are `select_claim`, `acknowledge_both`, and `defer`.
Selection records the owner's choice; it is not a machine determination of
truth. Every record retains both original claim IDs, a stable digest of the
reviewed pair, the owner's reason, and a timestamp. A stale pair is rejected.
The builder never changes or deletes source claims.

This is a decision-record contract, not yet a durable ledger or UI/API
workflow. Production integration must persist records inside the authenticated
owner's encrypted memory boundary, append rather than overwrite, serialize
concurrent decisions with a version/CAS check, and verify ownership on every
read/write. Until that adapter exists, these records must not be treated as
persisted resolutions or used to suppress retrieval.


### Decision-record input validation

Owner identifiers reject control characters, reviewed claim IDs must be
 distinct in both the conflict and the caller's expected pair, and explicit
 timestamps must be timezone-aware ISO-8601 values. These checks prevent
 ambiguous audit attribution and malformed ordering metadata. They do not
 provide durable storage, concurrency control, or authentication by themselves.


### Deterministic conflict presentation

Within each normalized subject/predicate group, structured claims are ordered
by stable claim ID before pairs are generated. Reordering the same input claim
set therefore produces the same pair orientation and result ordering. This is
for reproducible review and testing only; it does not rank claims by authority
or truth.


### Erasure preflight atomicity

Owner-memory erasure validates the complete namespace before revoking consent or deleting the encryption key. If an unknown, unsafe, or unmanaged file is present, the operation fails without changing consent, keyring state, or files. After a successful preflight, consent is revoked before key destruction and file unlinking. This ordering avoids a partial consent mutation on a rejected preflight; it does not make the multi-system erasure transaction atomic, so retries and durable coordinator evidence remain required.


### Erasure fence verification boundary

`OwnerMemoryService.delete_owner` no longer accepts a caller-supplied boolean as
proof that writers are fenced. It requires an injected trusted coordinator
verifier bound to the service; the verifier must return the literal boolean
`True` for the exact owner after blocking new work and draining active memory
operations. Missing, false, or raising verifiers fail closed before consent,
keyring, or file mutation. This is still an integration seam, not a distributed
fence implementation: production must inject a coordinator whose fence is
atomic with writer admission and whose evidence is durable and auditable.


### Runtime integration audit — erasure remains unavailable

The production API runtime constructs `OwnerMemoryService` without an
`owner_fence_verifier`. Consequently, `delete_owner` fails closed there; no
production erasure route may treat this primitive as enabled. The non-strict
local launcher still uses the compatibility `OwnerMemoryContextFactory`
backed by the legacy plaintext `MemoryStore`; it is not the encrypted
owner-memory service and must not be described as production storage.

The verifier callback currently runs once before preflight. It does not itself
hold an admission lock, drain active operations, invalidate already-open store
objects, or prevent a process holding a cached encryption key from writing
after verification. A callback returning `True` is therefore not sufficient
evidence for safe erasure. Keep production erasure disabled until every owner
memory read/write path participates in the same cross-process admission fence,
erasure holds that fence through consent/key/file mutation, and the coordinator
emits durable, auditable fence evidence. The local file lock used for an
individual memory-file transaction is not a substitute for this owner-wide
fence.

This audit is scoped to the current runtime wiring and memory service. It does
not establish account-wide deletion coverage for backups, exports, logs,
replicas, or other Yuki subsystems.


## API and production authorization boundary

The current ASGI memory routes live in `api/conversations.py`. They derive the owner from the authenticated session (never from request JSON), but the handlers call `MemoryConsentStore.is_enabled/set_enabled` and `OwnerMemoryService.list/remember/forget` directly. Those calls are not yet wrapped by `AuthorizationGateway` decisions or owner-operation leases. The route set currently covers consent GET/PUT, memory GET/POST, and memory DELETE; correction is available on the service but is not exposed by these routes.

This is acceptable only as a scoped local compatibility path, not as the strict production memory API. `api/launcher.py` deliberately constructs the legacy plaintext `OwnerMemoryContextFactory` only when strict mode is off. In strict mode it passes neither a memory service nor a consent store, and `api/runtime.py` rejects either dependency until shared central authorization is implemented. Preserve that guard; do not bypass it by injecting the current service.

The eventual production adapter must authorize each operation at the resource-owning boundary using the trusted session principal, a distinct action/resource pair, and the exact current policy revision. It must also acquire the same owner-operation lease used by all context retrieval and mutation paths. Consent withdrawal must fence in-flight context retrieval before returning success. The API must not treat an earlier allow decision, a service-construction-time check, or a verifier callback as a transferable capability. If authorization, lease acquisition, audit persistence, or generation validation fails, return an unavailable/denied response without touching memory state.

The production integration acceptance matrix must cover: (1) unauthorized CRUD and consent changes are audited and denied; (2) owner identity cannot be overridden in payloads; (3) policy-revision mismatch denies; (4) audit failure denies; (5) consent withdrawal races with context retrieval safely; (6) stale fencing generations cannot read or write; (7) erasure admission closure drains all operations before key destruction; and (8) strict launcher startup fails when the coordinator or encrypted storage adapter is absent. Until these conditions are implemented and tested, strict production memory remains intentionally unavailable.


### Same-process stale-handle hardening (defense in depth)

The encrypted store now supports explicit handle invalidation. The owner memory service keeps weak references to encrypted handles it creates and invalidates live handles for that owner after namespace preflight and before consent/key deletion. Invalidated handles reject reads, writes, and encrypted-backup key export; writes re-check invalidation immediately before atomic file replacement. This closes the straightforward case where a cached context adapter in the same process retains a DEK after successful erasure.

This is not the owner-operation coordinator. The weak-reference registry is process-local, does not serialize concurrent operations, cannot invalidate handles in another process or host, and cannot establish durable admission closure. The verifier must still guarantee cross-process admission closure and active-operation drain before this erasure primitive can be used in production. The local hardening must not be cited as distributed fencing or complete erasure proof.

### PostgreSQL coordinator implementation gate

The existing `PostgresConversationStore` is not a reusable owner-operation
coordinator. Its connection pool is configured with `autocommit=True`, its
schema is initialized through unversioned `CREATE TABLE IF NOT EXISTS`
statements, and its compatibility wrapper is designed for the conversation
store's SQL surface. It does not provide an owner-scoped transaction/lease
contract, durable schema migration tracking, lease renewal, admission closure,
or drain semantics. Do not add owner-memory fencing by borrowing its
connection wrapper or by treating its conversation-generation leases as
owner-operation leases.

An initial dedicated implementation now exists in
`core/postgres_owner_operation_coordinator.py`. It uses a separate
non-autocommit psycopg pool, a version marker, owner-state rows, unique
operation leases, monotonic generations, transactional admission, lease
validation/renewal/release, idempotent admission closure, drain polling, and
an erased tombstone. Its opt-in PostgreSQL integration tests are in
`tests/test_postgres_owner_operation_coordinator.py` and require
`YUKI_TEST_POSTGRES_URL` to target a disposable database.

The coordinator now also exposes `protect(lease)`, a transaction-scoped
context manager. It locks both the current owner-state row and lease row
(`FOR SHARE`) and retains those locks while the caller performs a short
resource side effect. A concurrent fence must update the owner-state row, so
it waits for the protected transaction to commit or roll back. This closes
the check-then-act race for callers that put the actual mutation inside this
context. A standalone `validate()` remains a point-in-time check and must not
be used as authorization for a later mutation.

This is coordinator bookkeeping, not yet a complete cross-resource fence.
In particular, a lease validation transaction cannot by itself make a later
filesystem rename atomic with PostgreSQL; an expired lease also cannot prove
that a crashed or partitioned worker has stopped executing arbitrary code.
No encrypted-memory CRUD, consent, context-retrieval, backup-key export, or
erasure path is wired to this coordinator yet, and it currently has no
independent durable audit adapter. Do not enable strict production memory or
perform key destruction based on this primitive alone.

The next integration must make each resource mutation enforce the current
generation at its actual commit boundary, define safe worker-stop/lease
expiry semantics, and hold a durable fence through all owner memory effects.
A drain timeout or database failure must leave admission closed. Failed
erasure remains fenced for an audited retry or operator recovery; it must not
silently reopen admission. Tests still required include independent
processes/connections, competing admission versus erasure, worker crash,
lease expiry/renewal, drain timeout, stale-generation side effects,
consent-withdrawal/context races, and retry after partial erasure.


### Reversible model-context admission gate

The PostgreSQL owner coordinator now has a separate reversible context gate
and context-use lease table. Context admission is distinct from general owner
CRUD admission and from terminal account-erasure fencing. A withdrawal flow
must stop new context leases, allow already-admitted requests to renew while
the gate is draining, wait for those leases to release or expire, persist
consent=false, and only then reopen the gate. If consent persistence or the
drain fails, the gate remains closed. Explicit owner memory list/correct/delete
operations can continue through the independent owner-operation admission
path while context use is drained.

The gate is a coordination primitive, not yet a production consent workflow.
The consent store is not transactionally coupled to PostgreSQL, so callers
must preserve the fail-closed ordering above and recover a stranded draining
gate only after verifying the persisted consent state. A context lease must
remain alive for the entire downstream model use, including streaming and
cancellation cleanup; merely leasing the snapshot read is insufficient.
Lease expiry alone is not proof that a partitioned worker stopped using
materialized context. Production integration still requires bounded request
lifetimes, reliable renewal, cancellation on renewal failure, authorization
and durable audit at the API boundary, and multi-process race tests. No
strict production memory path is enabled by this primitive.


Terminal owner erasure also counts outstanding context-use leases in its drain
and prevents their renewal after owner admission is fenced. This prevents the
new reversible context channel from becoming an untracked path around the
existing terminal owner-generation fence.


### Conversation-generation context lease integration

OwnerMemoryContextAdapter.context_use_scope() now exposes a renewable
lease with a loss signal. ConversationService enters that scope only after
conversation ownership, optimistic-version, interrupted-generation and replay
checks pass. It retains the scope across the consented memory snapshot and the
complete synchronous agent/model execution, then releases it on success,
provider failure, exception or cancellation cleanup. Renewal loss is fed into
the agent loop's cancellation predicate and prevents the result from being
persisted as a completed answer.

This integration is conditional on the supplied memory adapter exposing the
scope. The current strict production launcher still does not compose the
PostgreSQL coordinator with encrypted owner memory, and the API consent
withdrawal route has not yet been changed to drain this gate. Therefore this
work does not enable production memory or establish a complete end-to-end
withdrawal workflow. Streaming and disconnect behavior still require explicit
API-level verification.


## Consent transition implementation — fenced API path

The owner-memory service now routes consent changes through the reversible
context gate rather than writing the consent store directly. A per-owner
PostgreSQL session advisory lock serializes competing consent transitions
across API workers. The transition closes context admission, waits for prior
generation leases to drain, persists the requested value, reads it back for
verification, and only then reopens the matching gate generation. The API
consent GET/PUT handlers now use the owner memory service and authenticated
principal instead of calling the raw consent store.

If draining times out, persistence fails, read-back mismatches, or reopening
fails, the request returns unavailable and the context gate remains closed
unless reopening itself had already succeeded. A retry can continue from the
draining state, but automated crash-recovery/reconciliation is not yet
implemented. The advisory lock serializes active transitions; it does not
couple the JSON consent file and PostgreSQL transaction atomically. Strict
production authorization/audit composition remains unavailable, and these
changes do not enable strict production memory. The API-level race, competing
request, process restart, and PostgreSQL integration tests must pass before
this workflow can be considered production-ready.


## Interrupted transition recovery primitive

OwnerMemoryService now exposes an explicit recovery operation for a context
gate left draining by a process crash, persistence error, or failed reopen.
It serializes under the same per-owner advisory lock, resumes/creates a drain,
waits for old leases, reads the persisted consent value without changing it,
requires a literal boolean, and reopens only after that validation succeeds.
Invalid or unreadable consent leaves the gate closed.

This is an operator/service primitive, not an automatically scheduled
reconciler and not yet exposed as an HTTP endpoint. Startup must not blindly
reopen gates: deployment wiring needs a controlled recovery phase after the
consent store and PostgreSQL coordinator are both healthy. Recovery tests cover
a persisted disabled value and invalid consent state. PostgreSQL process-crash,
advisory-lock disconnect, and multi-instance integration tests remain required.

## Web launcher memory admission boundary

The default web launcher now leaves model-context memory and its consent API
disabled unless `YUKI_OWNER_COORDINATOR_DATABASE_URL` is explicitly configured
with a PostgreSQL database for the durable owner-operation coordinator. When
configured in non-strict/local web mode, the launcher constructs the
PostgreSQL coordinator, creates the consent store, and transfers coordinator
ownership to the API runtime for orderly shutdown. The runtime then constructs
OwnerMemoryService and its fenced context adapter; the legacy
process-local OwnerMemoryContextFactory is not used by this launcher.

Without that environment variable, the launcher passes no memory consent
store, no coordinator, and no memory context factory. The runtime therefore
does not expose memory consent or retrieval through the web API. This is an
intentional fail-closed behavior, not a transient fallback. Strict/public
production mode continues to reject memory dependencies until the shared
central authorization and durable audit adapters are composed.

The configured PostgreSQL database must be a dedicated, managed database with
appropriate TLS, credentials, backups, availability, and schema-migration
controls. The environment variable contains a secret and must be supplied via
the deployment secret manager, never committed to configuration files or
logs. This configuration enables the fenced local-web memory composition; it
does not by itself establish strict production authorization, durable audit,
or full account-erasure coverage.

### Context lease timing input validation

The owner-memory service validates context lease TTL and renewal intervals
before asking the coordinator to create a lease. TTL must be a finite numeric
value from 1 through 3,600 seconds; renewal must be finite, at least 0.01
seconds, and strictly shorter than the TTL. Booleans, strings, non-finite
values, and out-of-range values are rejected before admission. The coordinator
repeats its own TTL validation at the persistence boundary. This is input
hardening only: it does not replace database statement/network timeouts,
worker cancellation, lease renewal monitoring, or PostgreSQL crash-recovery
tests.

### PostgreSQL process-boundary validation

The opt-in coordinator integration suite includes independent-process contention
for the per-owner advisory transition lock, process-termination lock release,
and expiry of owner-operation and model-context leases. Run it only against a
disposable PostgreSQL database by setting `YUKI_TEST_POSTGRES_URL`. The suite
creates unique owner IDs and intentionally retains their coordinator
tombstones. A skipped suite is not evidence of PostgreSQL correctness; CI must
provide an isolated disposable database before these checks can be a release
gate. These tests do not yet simulate arbitrary network partitions or validate
the behavior of every managed PostgreSQL provider's failover mode.

### Consent recovery failure-path and numeric-bound validation

The explicit recovery primitive is covered for interrupted withdrawals, invalid
persisted values, drain timeouts, and consent-store read failures. Recovery
must not mutate consent, and it must not reopen the context gate unless the
drain completed and the persisted value is a literal boolean. Lease timing and
recovery timeout validation also rejects integers too large to convert safely
to floating-point values; malformed numeric input fails before lease or
transition admission. These are service-level regression tests, not a
substitute for PostgreSQL-backed process-restart tests or a durable audit trail.

## Durable PostgreSQL consent and atomic gate transition

The web launcher now composes `PostgresMemoryConsentStore` over the same
PostgreSQL coordinator database instead of a workspace JSON consent file.
Consent is stored per owner in `yuki_owner_memory_consent`; missing rows mean
disabled. The table is installed by coordinator schema version 2. Existing version-1 databases are upgraded additively in the same migration transaction; existing owner state, leases and context gates are retained.
The adapter validates literal booleans and delegates reads/writes to the
coordinator.

For service-level consent changes, the coordinator provides
`commit_memory_context_transition(drain, enabled)`. It locks the exact
draining gate generation, verifies that no prior-generation context leases
remain, writes the new consent value/revision, and reopens the gate in the
same PostgreSQL transaction. A crash before commit leaves both the previous
consent and draining gate unchanged; a crash after commit leaves both the new
consent and open gate durable. A stale drain token or active lease rejects the
entire transaction. The service retains the JSON-store compatibility path for
legacy/test compositions that do not implement this atomic method.

This removes the cross-store JSON/PostgreSQL split for the configured web
launcher. It does not yet provide complete audit coverage for every owner operation,
central authorization for strict production, database backup/restore
validation, or provider failover testing. Existing deployments must allow the
coordinator to create the new table; migration is additive and advances the coordinator schema marker from version 1 to version 2. Strict/public production memory remains
disabled pending the shared authorization and audit integration.


## PostgreSQL owner audit chain — initial integration

The PostgreSQL owner-operation coordinator now creates an owner-scoped
append-only event table with a monotonically increasing per-owner sequence,
unique event IDs, payload digests, previous-event hashes, and event hashes.
A dedicated per-owner audit-head row is locked during each append, so
concurrent writers for one owner cannot allocate the same sequence. Different
owners have independent chains. Coordinator schema v3 adds the audit event and
head tables; existing v2 databases are upgraded additively, and v1 databases
advance through v2 to v3 in the same migration transaction.

The public append method accepts a digest rather than raw event payloads.
Callers must hash canonical, minimized metadata and must never place prompts,
memory text, credentials, session tokens, or other secrets in audit fields.
The initial integration records memory-consent transitions in the same
PostgreSQL transaction as the consent revision and context-gate reopen.
If audit insertion fails, the consent change and gate reopen roll back too.

The `verify_owner_audit_chain` method checks contiguous sequence numbers,
previous-hash links, and event hashes. The chain is tamper-evident against
accidental or partial modification, not tamper-proof against a database
administrator able to rewrite the entire chain. No external hash anchoring,
retention/deletion policy, key separation, SIEM export, or account-erasure
integration is implemented yet. Do not claim this is a complete compliance
audit system or use it to retain personal data after an erasure request.
Strict production memory remains disabled until shared authorization,
complete audit coverage, retention controls, and operational validation are
in place.
