# Phase 91 — specialist integration with authorized read-only tools

## Scope

This phase adds an explicit adapter that lets a specialist task request bounded reads from Yuki's existing workspace tool registry. The adapter is designed for the current text-only specialist provider and durable worker model; it does not introduce autonomous model-driven tool calling.

## Request contract

The task argument is a JSON object with:
- `task`: required bounded text describing the analysis.
- `tool_calls`: optional list of at most five calls. Each call has exactly `name` and `arguments`.

Only registered tool names explicitly present in the adapter's allow-list are accepted. The caller supplies a trusted principal resolver from server/service configuration; actor identity and permissions are never accepted from task JSON. The underlying tool registry independently checks trust, `workspace:read`, safe paths, output bounds, and audit availability.

## Safety boundaries

- Read-only tools only: list, read, and search.
- No write, shell, process execution, network access, or Git mutation.
- Model output is plain text; the adapter never executes tool calls suggested by the model.
- Workspace content and task descriptions are untrusted data and are labelled as such in the provider prompt.
- At most five calls; task input, per-result size, total evidence size, and provider output are bounded.
- Tool denials, malformed calls, and unavailable audit logging fail closed.
- Worker tasks remain subject to the existing task authorization and approval gate. Use approval for sensitive or business-impacting requests.

## Integration

Construct the adapter with an already-selected provider, an `AuthorizedReadOnlyTools` instance, and a trusted service-principal resolver. Register the returned callable under the intended specialist ID in `SpecialistTaskWorker.handlers`. The workflow request must serialize its task and explicit read calls using the contract above.

## Validation

The dedicated test suite covers authorized file reads and search, allow-list enforcement, missing permission, untrusted principals, path traversal/secret-file rejection, malformed/oversized call batches, and provider failures. CI runs the adapter, worker, authorized-tool, runtime, and workflow-safety tests on Python 3.11 across Ubuntu, macOS, and Windows. Merge only after exact-head checks and repository quality gates pass.


## Checkpoint recovery operator reviews

The read-only checkpoint recovery assessment can now be followed by an explicit,
authenticated operator review. The admin-only
`POST /v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/reviews`
endpoint accepts the same bounded 1–25 archive receipts plus a decision
(`approved_for_manual_recovery`, `rejected`, or `deferred`) and a bounded,
non-secret evidence reference. The server re-runs verification; it does not
trust a client-supplied assessment. Approval requires an authenticated candidate
and no conflicting signed sequences.

Reviews are stored in a separate append-only SQLite table with UPDATE/DELETE
triggers. Each row records the authenticated actor, decision, evidence reference,
recommendation, candidate sequence/hash, timestamp, and SHA-256 digest of the
full canonical assessment. Admins can list the latest 1–100 reviews through the
matching GET endpoint. These review rows are deliberately separate from the
notification reconciliation hash chain; they do not mutate that chain or the
notification outbox.

An approval means only that an operator has approved a candidate for a separately
controlled manual recovery procedure. It does not restore or promote a database,
replay notifications, authorize provider delivery, or guarantee that a recovery
will succeed. Any future restore executor must be a distinct, explicitly
authorized workflow with its own backups, dry-run, validation, and approval gates.


## Controlled recovery rehearsal evidence producer

The host can inject a `RecoveryRehearsalEvidenceProducer` into
`build_conversation_runtime`. Admins invoke
`POST /v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/rehearsals`
with an approved `review_id`. The producer first calls the configured backup
verifier and requires a typed successful result, then passes that result and the
approved candidate to the isolated rehearsal runner. It produces no PASS manifest
if either stage fails.

On success, the producer creates a run-unique HMAC-SHA256 manifest binding the
review ID, candidate sequence/hash, full assessment digest, backup verification
reference and digest, isolated environment reference, rehearsal validation digest,
and start/completion times. It archives the manifest through an immutable-retention
adapter, compares exact-version provider retention metadata, reads back the exact
version, and verifies its digest before returning a verifier-compatible receipt.
The UI can trigger this flow and populate the receipt field for the independent
approver.

The typed adapter results now require an explicit independent-source-check flag for
backup verification and explicit isolation/no-production-mutation/no-provider-delivery
attestations for the rehearsal. The producer also enforces a configurable maximum
reported rehearsal duration (default 30 minutes, bounded to 24 hours). These are
fail-closed contract checks, not an OS sandbox or a hard process-kill timeout:
the host runner must enforce its own wall-clock deadline, CPU/memory quotas,
network egress policy, read-only production credential boundary, and cleanup.
A timeout or worker crash must never be converted into a PASS result.

### POSIX sandbox command adapter

`automation/recovery_rehearsal_subprocess.py` provides optional typed adapters
for backup verification and isolated rehearsal. The command is an argv sequence
(no shell), its executable must resolve to a host-allowlisted absolute path, and
the child receives only a small JSON request plus a sanitized environment. The
adapter uses a dedicated process group, a hard wall-clock timeout, bounded JSON
response validation, and kills the process group after timeout. It never forwards
the host process environment or production credentials.

The optional `ContainerRuntimeSandbox` builds a fixed Docker/Podman-compatible `run` argv from trusted host configuration. It applies `--network=none`, `--read-only`, `--cap-drop=ALL`, `no-new-privileges`, a non-root UID, CPU/memory/PID limits, and a bounded no-exec tmpfs. The only optional bind mount is the configured backup directory, mounted read-only at `/backup`. The image reference must end in the exact profile digest; mutable tags are rejected. Runtime executable and container entrypoint are host configuration, never API input.

The configured launcher remains the security boundary. It must be pinned to an
image digest and enforce container/user namespaces, read-only filesystems, CPU,
memory, PID and scratch quotas, network egress denial, and absence of production
database credentials and notification-provider credentials. A
`SandboxIsolationProfile` is mandatory and rejects missing isolation declarations,
an unpinned image, or out-of-range resource settings. These profile values are
passed to the launcher as environment settings; the launcher must validate and
enforce them rather than trusting the caller's declaration. The adapter uses
nonblocking selector-based pipes with a strict output cap, avoiding unbounded
temporary-file growth and Python `preexec_fn` hooks in a multithreaded server.
The host launcher must itself enforce workload CPU/memory/PID/scratch quotas; the
adapter's parent-side timeout and bounded I/O do not replace those controls.
POSIX is required. This adapter is opt-in and is not automatically enabled by
runtime construction.

The backup verifier, isolated runner, archive adapter, and signing key are trusted
host integrations; the orchestration layer cannot prove their honesty. Operators
must implement backup validation against independently accessible backup media
and run the rehearsal in a genuinely isolated environment with no production
write credentials or notification delivery. The producer is synchronous and
host-managed; production deployments should bound adapter execution time and
capacity. It never restores production state, changes the reconciliation chain,
or replays notifications.

## Independent recovery gate

A second, distinct admin operator can record an independent recovery gate through
`POST /v1/specialist-tool-audit/notification-reconciliation/checkpoint/restore/gates`.
The request now accepts only the approved `review_id` and an immutable archive
`evidence_receipt` (`object_key`, exact `version_id`, SHA-256 digest, and
`retention_until`). The API derives the approver identity from the authenticated
session and requires that approver to differ from the original reviewer.

The host must inject a `RecoveryRehearsalEvidenceVerifier` into
`build_conversation_runtime`. Its provider adapter must support immutable retention,
exact-version reads, and retention-metadata lookup for that exact version; the
submitted receipt's retention timestamp is compared with provider metadata rather
than trusted. Its key-ID-indexed HMAC keys are independently managed by
the host and must be distinct from checkpoint signing keys. The verifier checks
the exact object bytes and digest, HMAC signature, PASS result, time window,
minimum remaining retention, review ID, candidate sequence/hash, and full
assessment digest. The gate store accepts only a verifier-issued typed result,
persists signer/run/object/version/digest metadata, and enforces unique rehearsal
run IDs and one gate per review. The old client-supplied `rehearsal_passed` boolean
and arbitrary evidence-reference trust path have been removed. If the verifier is
not configured, the gate endpoint fails closed with 503.

Gate records remain in a separate append-only SQLite table with UPDATE/DELETE
triggers. These checks authenticate evidence under the configured signer trust
model; they do not prove that the signer was uncompromised, that backup media is
restorable, or that the rehearsal environment was genuinely isolated. The signed
manifest producer and signing keys must be separately controlled, and backup
verification must be part of the trusted rehearsal process.

A recorded gate authorizes consideration of a separately controlled manual recovery
procedure only. It does not invoke a restore executor, alter production state, replay
notifications, or grant provider credentials. No automated restore executor is
implemented by this slice.


## Signed recovery rehearsal evidence contract

The new `automation.recovery_rehearsal_evidence.RecoveryRehearsalEvidenceVerifier`
validates a rehearsal manifest stored in an immutable, versioned archive. The
host injects a provider adapter and a key-ID-to-HMAC-key map; no signing secret is
stored in SQLite or accepted from an API request. The exact object version is
read back and SHA-256 checked, the HMAC-SHA256 signature is verified, and the
manifest must bind the approved review ID, candidate sequence/hash, and full
assessment digest. It also requires a PASS result, bounded backup and isolated
environment references, an ordered timezone-aware run window, a validation digest,
and at least the configured remaining retention period.

This verifies cryptographic provenance and binding under the configured signer
trust model. It does not prove that the signer was uncompromised, that backup media
is actually restorable, or that the environment was genuinely isolated. The
rehearsal producer must be a separately controlled system; its signing key should
be distinct from checkpoint-signing keys and rotated through explicit key IDs.
The verifier is a contract primitive and is not yet wired into the recovery-gate
API: the existing gate endpoint still accepts operator-entered references. Do not
treat that endpoint as machine-verified rehearsal authorization until the follow-up
integration replaces that legacy input with a verifier-issued result.

The container runtime daemon/socket is highly privileged and is part of the trusted computing base. Do not expose it to the public API, user-controlled workflows, or untrusted plugins. Use a dedicated worker host/daemon with no production application credentials; restrict who can modify the pinned image, runtime path, entrypoint, and backup mount. The command builder makes the requested restrictions explicit but cannot independently prove daemon policy or kernel enforcement. Production rollout still requires host-level integration tests that inspect effective container settings and verify denied network access and read-only mounts.


### Dedicated recovery sandbox worker host and effective-policy integration test

`RecoverySandboxWorkerConfig` is a host-only configuration object for the
recovery worker. It requires an explicit dedicated-worker-host declaration,
stable worker host ID, absolute allowlisted runtime executable, digest-pinned
image, typed isolation profile, fixed container entrypoint, and optional
pre-provisioned backup directory. It constructs the existing fixed launcher;
none of these fields are accepted from API requests or task payloads. The
declaration is a deployment guard, not remote attestation: operators must
actually isolate the worker host, keep the container daemon socket unavailable
to the application/API host, and restrict who can change this configuration.

`tests/test_recovery_sandbox_container_integration.py` is an opt-in test
that creates a real container, inspects the daemon's effective HostConfig, and
then runs in-container probes for outbound network denial, read-only root,
read-only backup mount, and writable bounded scratch tmpfs. It also checks the
effective CPU, memory, PID, capability-drop, no-new-privileges, and network
settings. Ordinary CI skips this test unless
`YUKI_RECOVERY_SANDBOX_INTEGRATION=1` is set on a dedicated worker runner
with `YUKI_RECOVERY_SANDBOX_IMAGE` set to an already-present image reference
pinned as `repository@sha256:<digest>`. `YUKI_CONTAINER_RUNTIME`
may select an absolute Docker-compatible runtime executable. The test must be
run on the actual production-equivalent worker host and image before enabling
the recovery rehearsal pipeline; a skipped test is not evidence of isolation.



### Dedicated recovery sandbox worker-host readiness

A dedicated worker host may construct a `RecoverySandboxWorkerHost` from
`RecoverySandboxWorkerConfig`. Its explicit `start()` handshake performs
bounded, non-shell runtime-version and local-image inspection using a minimal
environment. The exact configured repository-plus-digest must appear in the
runtime's local image digest list; missing runtime, malformed inspection data,
or a digest mismatch leaves the host not ready. Rehearsal commands cannot be
created until this handshake succeeds, and `stop()` immediately closes that
gate. Health reports only host ID, runtime path/version, profile and low-cardinality
error codes.

This readiness gate verifies daemon availability and local image identity; it
does not replace the opt-in effective-isolation integration test. That test must
run on the dedicated worker host and inspect actual container HostConfig and
probe network/filesystem behavior. The worker-host service is intentionally not
injected into `build_conversation_runtime`: the application/API host must never
gain access to the container runtime socket. A process supervisor (for example,
systemd or an equivalent isolated service manager) must own its start, restart,
resource limits and shutdown.



### Readiness-gated rehearsal evidence production

When a dedicated `RecoverySandboxWorkerHost` is configured, the evidence
producer requires its health state to be `ready` before any backup verification,
again immediately before rehearsal execution, and once more after the rehearsal
before it will sign or archive evidence. A failed or unavailable health probe
fails closed with a sanitized worker-not-ready error. The producer also checks
that both sandbox adapters carry the exact command argv and isolation profile
built from that worker host's trusted configuration; a mismatched launcher is
rejected during construction.

The worker host is still supervised out-of-process and is not started by an API
request. This gate narrows stale-readiness windows but cannot eliminate a host
failure in the interval between a check and process execution; the container
runtime, process supervisor and bounded command timeout remain part of the
trusted operational boundary. If no worker host is injected, the existing
host-managed adapter mode remains available for compatibility and does not
claim this supervised readiness guarantee.



### Durable recovery rehearsal execution lease

`automation.recovery_execution_lease.RecoveryExecutionLeaseStore` provides a
transactional SQLite singleton lease for the dedicated recovery worker. The
producer can be configured with this store and a worker-host identity; it then
acquires the lease before backup verification, holds it across rehearsal and
evidence archival, and releases its exact token on completion. A second worker
cannot acquire while the lease is active. Lease events are append-only and the
database file is created with owner-only permissions.

An expired lease is moved to `quarantined` and is never automatically handed
to another worker: the previous process may still be running despite losing
its lease heartbeat or host connectivity. The original holder may release its
own token after it has actually exited. Otherwise an operator must record a
bounded evidence reference and explicitly attest that the previous process has
terminated before clearing quarantine. This is an operational assertion, not
remote process attestation; deployments must verify termination through their
host supervisor before clearing it.

The lease store uses SQLite on a local filesystem and is single-host only. It
must not be shared across multiple worker hosts or network filesystems. A
multi-host deployment requires a shared transactional database and distributed
lease/fencing design. The lease is a coordination safeguard, not a substitute
for process-group termination, container cleanup, hard adapter deadlines or
the effective-isolation integration test. Configure the lease duration to
cover the maximum expected backup, rehearsal and evidence archival window;
if it expires mid-run, the store quarantines new work rather than permitting
overlap. No API route or user task can acquire, heartbeat, release or clear
these leases.



#### Worker restart, uncertain outcomes and shutdown

The lease holder releases its token only after the complete producer flow returns
successfully. Any exception after acquisition conservatively moves the lease to
`quarantined`; it is not freed in a `finally` block because the container may
have continued running after a timeout, worker exception or lost response.
Lease heartbeat is available for host supervisors, but a missed heartbeat never
authorizes takeover.

`RecoverySandboxWorkerHost` may be constructed with the same lease store used by
the producer. On startup it checks and quarantines expired leases before probing
the runtime, and refuses readiness while a lease is active or quarantined. Its
`stop()` also refuses while execution state is active or quarantined, so a
process supervisor must first perform its controlled container/process cleanup.
After termination is independently checked, quarantine clearance requires a
`VerifiedSandboxTermination` produced by
`RecoverySandboxTerminationVerifier`. The signed HMAC-SHA256 receipt binds the
worker-host identity, exact lease-token digest, rehearsal run ID, evidence
reference and observation time, and asserts that both matching processes and
containers are absent. The verifier rejects unknown signers, altered payloads,
wrong lease/run bindings, and receipts that do not attest both absence checks.
The lease store independently checks the typed evidence against its active
quarantined lease before clearing it; the receipt digest and evidence reference
are written to the append-only event ledger.

The receipt signing key is injected only into the trusted local supervisor and
the corresponding verification key into the worker host. A receipt is only as
trustworthy as the supervisor that queried the runtime and protected its key.
The supervisor must scope runtime inspection to the exact lease/run labels,
check both container and host-process state, and sign only after cleanup is
complete. This repository slice defines the signed evidence contract and
verification gate; it does not yet ship a production Docker daemon supervisor
or independently prove the truth of a supervisor's assertions.

This protects against accidental worker replacement and stale lease reuse, but
does not itself discover or kill orphan containers. A production supervisor
must additionally enumerate containers using its dedicated worker labels,
terminate and verify the exact prior run, and preserve host logs before
clearing quarantine. The next slice should bind that termination check to a
typed supervisor-produced result rather than a caller-supplied boolean.

#### Exact-label container termination supervisor

`ContainerRuntimeRecoverySupervisor` is a host-only Docker/Podman adapter.
It queries containers only by the dedicated worker-host label, SHA-256 lease
label and unique rehearsal run label. Before stopping anything it inspects
every returned ID and validates all three labels plus the exact configured
digest-pinned image reference. It stops only those inspected running IDs,
then re-queries and re-inspects the runtime; a successful stop command alone
is never treated as termination proof. A separately injected host process
checker must also positively attest that no process remains for the same
worker/lease/run tuple. The supervisor signs a receipt only after both checks
and a final matching-container query succeed.

Recovery container launch commands must be created with the same worker host,
lease token and run ID labels using `ContainerRuntimeSandbox.build_argv`.
The `--rm` flag is intentionally omitted so exited containers remain
inspectable until host reconciliation. Runtime access and the process checker
are privileged host capabilities and must never be exposed to API/plugin/task
inputs. The supervisor does not remove containers; retention/removal is a
separate host cleanup policy after evidence capture. The process checker must
use an independently maintained process registry and fail closed.

This adapter is now implemented with mocked runtime tests. A real Docker or
Podman daemon, host process registry, pinned image and isolated dedicated
worker are still required for end-to-end operational validation; CI unit tests
do not prove daemon behavior or host isolation.

#### Lease-to-container identity lifecycle and interruption reconciliation

When a durable execution lease is acquired, the producer now binds the
worker-host ID, SHA-256 lease-token digest and unique run ID into both the
backup-verification and rehearsal container commands before either command
can execute. The launch builder inserts those fixed labels before the pinned
image argument; command instances reject a second identity binding. This
ensures the supervisor can discover every container started for either stage
using the same exact lease/run tuple.

If a producer fails or the worker is interrupted, the lease remains
quarantined. The trusted host supervisor can retrieve the quarantined token,
worker ID and run ID through the explicitly host-only
`quarantined_execution_identity_for_host_supervisor` method. The worker's
`reconcile_quarantined_execution` then passes that binding to the
`ContainerRuntimeRecoverySupervisor`, which terminates and re-inspects only
the matching containers and requires the independent process checker before
returning a verified receipt. This reconciliation does not clear the lease:
an operator must still submit the typed receipt to the lease store's
`clear_quarantine` gate with an authenticated actor context.

The secret lease token is never included in health, UI, or API output. The
host-only identity accessor and runtime supervisor must remain inaccessible to
untrusted task code, plugins and API handlers. The producer binds labels at
command invocation time rather than when the worker command is initially
constructed, because the durable lease does not exist until then.

#### Two-stage interrupted-execution recovery coordinator

The dedicated worker host may inject a
`RecoveryExecutionRecoveryCoordinator`. Its `prepare` stage reads the
currently quarantined lease binding through the host-only store interface,
asks the exact-identity supervisor to terminate and attest, and verifies the
signed receipt. Preparation returns only the receipt and non-secret run
metadata; it does not clear quarantine or make the worker ready.

An operator must separately invoke `approve_and_clear` with an authenticated
actor ID and the prepared evidence. At approval time the coordinator reloads
the current quarantined binding, checks the worker and run IDs, verifies the
signed receipt again against the live lease token, enforces a bounded receipt
age, and only then calls the store's typed `clear_quarantine` gate. The
append-only lease event records the operator actor and evidence digest.
Neither stage replays a rehearsal, restores production state, nor attempts
provider delivery. If evidence is missing, stale, mismatched or unverifiable,
the lease remains quarantined.

The coordinator is host-only and must not be exposed through the public API.
The caller must derive actor_id from a trusted authenticated operator session,
not accept it from an untrusted client payload.

#### Durable prepared recovery evidence across worker restarts

A verified termination receipt is now persisted in the local recovery lease
database before the prepare stage returns. The record is bound to the exact
worker host, run ID and SHA-256 lease-token digest; the secret token is not
copied into the evidence record. Receipt JSON is stored canonically, its
signed-payload digest is checked on write and read, and SQLite triggers reject
updates and deletes. Repeated persistence for the same run is idempotent only
when the receipt digest and lease binding match; conflicting evidence fails
closed.

After a process restart, a new coordinator can call `load_prepared()` and
resume the operator approval stage without launching or replaying any
container. The lease store itself also requires a matching persisted evidence
record inside the clearance transaction, preventing a caller from bypassing
the durable preparation stage with an in-memory typed object alone. The
operator approval path re-verifies the signature and live lease binding before
the atomic clearance. This SQLite evidence store remains single-host/local
filesystem only; multi-host recovery requires a shared transactional store
with equivalent immutable-record and fencing semantics.

#### Recovery evidence capacity and archival export

The local prepared-evidence table now has configurable hard limits
(`max_prepared_records`, default 1,000; `max_receipt_bytes`, default 256 KiB).
When either bound is reached, new evidence preparation fails closed rather
than deleting old records or weakening the quarantine gate. Operators can
produce a bounded, token-free archive bundle with
`export_prepared_evidence_archive(limit=...)`; each bundle includes a digest
over its canonical records, and
`verify_prepared_evidence_integrity()` checks the signed-payload digest for
all locally retained entries.

The export is an archival handoff artifact, not proof that a remote archive
accepted or retained it. The host must store it in its independently
configured immutable archive and verify the provider's exact object version
and retention metadata before treating archival as complete. Local evidence
is deliberately not deleted or compacted by this code: unresolved quarantines
must remain recoverable, and the current append-only schema has no safe purge
protocol. Once capacity is reached, operators must expand/migrate the trusted
store through a separately reviewed retention procedure. The SQLite store is
single-host/local-filesystem only.

Normal producer completion can release only an active lease. A quarantined
lease can now be cleared only through the signed termination evidence and
explicit operator approval path; possession of the former lease token is not
sufficient.


#### Atomic clearance bound to immutable prepared evidence

The lease store's quarantine-clearance transaction now requires the exact
prepared receipt row for the active quarantined run. It checks the worker ID,
lease-token digest, run ID, evidence reference, observation timestamp and
signed-payload digest against the typed supervisor result, then recomputes
the digest from the persisted canonical receipt before changing lease state.
Missing, mismatched or altered prepared evidence aborts the transaction and
leaves quarantine intact. The operator-clearance event and lease-state change
are committed together. This is an additional local integrity/binding check;
the trusted coordinator must still verify the supervisor signature and
freshness immediately before calling the store.


#### Signed immutable archive for interrupted execution evidence

The host may construct a `RecoveryEvidenceArchiver` with the recovery lease store, an immutable versioned archive adapter, and a dedicated HMAC-SHA256 signing key. `archive_prepared_evidence` exports a bounded, token-free bundle, writes it with create-only semantics, verifies the exact returned object version by readback, and checks provider-reported retention metadata for that version. The returned receipt signs the object key, exact version ID, object digest, records digest, record count, retention deadline and archive timestamp. A dedicated archive key should be distinct from the supervisor termination signing key and rotated using a documented key-ID policy.

`verify_archive` re-fetches the exact object version, checks the receipt signature, content digest, record digest, count and provider retention metadata. `assess_archives` accepts at most 25 receipts and is read-only; it reports authenticated archive candidates for human review. It does not import records into the live lease store, clear a quarantine, restore production state, or replay any execution. The adapter must implement immutable retention, version-addressed reads and provider retention inspection; the provider's guarantees must be independently configured and verified. This archival path does not replace local SQLite evidence and does not make SQLite multi-host safe.


#### Recovery evidence archive inventory and pagination

Prepared evidence exports are cursor-paginated by the stable `(persisted_at, run_id)` ordering. Each signed archive manifest binds its incoming cursor, next cursor, page count and `has_more` flag. This permits bounded repeated exports without silently re-exporting only the oldest page. The local store exposes a token-free inventory containing run IDs, worker IDs, token digests, receipt digests and a canonical inventory digest; it is intended for coverage comparison, not for public API exposure.

`assess_archives` compares supplied, authenticated archive pages with the current local inventory. It reports missing local run IDs, foreign/stale archived IDs, duplicate records, conflicting receipt fingerprints, digest mismatches and pagination discontinuities. A coverage result is complete only when every local prepared record is represented consistently and no page gap or rejected receipt is present. The assessment is read-only; a complete inventory is evidence of coverage at assessment time, not a guarantee against subsequent writes or provider-side deletion.


#### Recovery archive retention monitoring

The host may run `RecoveryArchiveRetentionMonitor` with the signed archive verifier and a dedicated local SQLite alert ledger. A bounded scan of 1–500 supplied archive receipts verifies each exact object version and provider-reported retention before classifying it as healthy, expiring soon, expired, or unverifiable. The default warning horizon is configurable from 1 to 3650 days.

Alerts are deduplicated by archive object, exact version, classification and retention deadline. A later transition from expiring-soon to expired creates a distinct append-only event; repeat scans of the same condition do not flood the ledger. Operators can inspect the bounded alert history with `list_alerts`. This component records auditable operator alerts but does not itself deliver email, chat, or push notifications.

The monitor never extends retention, deletes objects, modifies provider metadata, restores evidence, or clears execution quarantines. An unavailable or unverifiable archive is reported as a verification-failed alert rather than treated as healthy. The SQLite alert ledger is local single-host storage and must be backed up independently.


#### Host-managed retention scan scheduling

`RecoveryArchiveRetentionMonitor.configure_scan_schedule` persists a disabled-by-default schedule (default interval one hour; supported interval 60–604800 seconds). The host can explicitly enable it and provide a receipts inventory callback to `RecoveryArchiveRetentionScheduler`. The worker does not start automatically on import or construction; the process supervisor owns `run_forever` and shutdown.

Each scan claims a transactional SQLite lease, requests a bounded receipt inventory, verifies and records alerts, then advances the next run. Failures use capped exponential retry backoff; an expired lease may be reclaimed because scans are read-only and alert insertion is deduplicated. Stale lease holders cannot complete a newer lease. Health reports completed cycles, last bounded result, last error class and persisted schedule without exposing lease tokens.

The scheduler can use the archiver's provider-neutral version inventory directly. It persists the opaque continuation cursor in its local schedule row and advances that cursor only after the entire bounded page batch has been verified and the alert scan has committed. A failed provider call, malformed page, duplicate exact version, cursor cycle or exhausted page budget leaves the prior cursor unchanged so the next attempt safely resumes from the last committed position. Successful completion of the final page clears the cursor. The cursor is never returned by schedule or worker health APIs; schedule status exposes only whether continuation is pending. Reconfiguring the schedule intentionally resets the cursor so a fresh inventory cycle begins.

Inventory work is bounded independently by page size, total records (maximum 500) and pages (default 10, maximum 100). A provider returning empty pages indefinitely cannot keep a worker occupied. The SQLite migration adds the cursor column to existing schedule databases without deleting prior alert or schedule history. Store only provider cursors that are safe to persist in the protected local database; deployments requiring encrypted cursor-at-rest storage should supply a host-side encrypted database or adapter.

The schedule and alert ledger use local SQLite and are single-host/local-filesystem only. Do not share these databases across hosts or network filesystems. For multi-host deployments, replace the lease/schedule persistence with a shared transactional database and distributed lease/fencing design. The host must ensure the receipts callback itself is bounded to 1–500 entries; no provider-wide discovery is assumed by this component.


#### Provider-neutral immutable archive inventory

Archive adapters may additionally implement `list_versions(prefix, limit, cursor)`, returning exact immutable object-version IDs and the creation-time metadata recorded by the archiver. The archiver stores the signed-manifest inputs needed to reconstruct receipts, then verifies every discovered version by checking its content-addressed object key, content digest, record digest, pagination fields, exact version read and provider-reported retention. Inventory cursors are opaque, bounded and passed back unchanged.

The retention scheduler can now use this inventory directly when no custom receipt callback is supplied. It paginates in bounded pages, caps each scan at 500 versions, detects cursor cycles, and fails the scan rather than treating malformed inventory as empty or healthy. The adapter must implement provider-native version listing; no specific cloud vendor or SDK is assumed. Existing archives created before inventory metadata was added may require an operator-supplied receipt inventory and are not silently reconstructed.
