# Trusted execution supervisor: authorization and recovery contract

**Status: partially implemented primitives; trusted supervisor not implemented.**
The repository contains the gate image, Docker lifecycle client, identity
binder, authorization session, durable pre-create reservations, exact-label
provisioning-recovery orchestration, and durable release-intent store APIs.
No trusted supervisor composes these pieces; no production-owned identity
verifier or independent recovery loop is wired; and worker sandbox execution
is not protected by the gate. Reservations now make ambiguous pre-create
outcomes discoverable by an exact immutable Docker label, but recovery remains
manual orchestration scaffolding until a trusted supervisor owns verification,
reconciliation, and cleanup.

## Security objective

A task may cross the gate release boundary only when the supervisor has
validated, from the shared durable store:

- the exact task is still running and its lease is unexpired;
- the lease is owned by the expected worker and, for registered workers, by
  the exact fresh worker-session hash;
- a specialist child worker's parent session is still fresh and current;
- the approval is bound to the current request digest;
- when strict approval-session enforcement is enabled, the approving session
  exists, is unrevoked, and has not expired;
- the persisted execution-spec record is owned by the task owner and its
  canonical digest matches the immutable task reference;
- the container ID, image digest, exact argv, and gate process identity match
  the prepared execution context.

All decisions must fail closed. The worker's current point-in-time approval
check is not a release authorization boundary.

## Pre-authorization provisioning crash gap

The pre-create crash gap is partially addressed by writing a durable,
non-authorizing reservation before Docker is invoked. The Docker client
deliberately refuses name-only cleanup when `docker create` times out or loses
its response, because a generated name is not proof of ownership. The
reservation's immutable label makes an ambiguous daemon-side create discoverable
after a process crash. However, safe automatic reconciliation is not complete:
there is no production supervisor-owned verifier or independent recovery loop,
and the recovery function still requires a trusted verifier callback. Until
that owner exists, ambiguous outcomes must remain unresolved rather than being
cleaned up by a worker or an ad-hoc predicate.

The workflow store now persists a non-authorizing `execution_provisioning_reservations` record before Docker create. `create_execution_provisioning_reservation(...)` validates the caller's current task version and session-fenced lease at reservation time, plus fresh worker and parent sessions, owner-bound immutable execution spec, image/argv digests, and request-bound approval (including strict active-session checks). It generates a random reservation ID and unique container name and returns the exact Docker label `com.yuki.execution-reservation=<reservation_id>`. The reservation is not an authorization and cannot deliver a token.

`create_execution_release_intent(...)` requires a reservation ID. It validates that the reservation is still provisioning and exactly matches the task, worker and parent session identities, owner, request digest, approval session, execution spec, image digest, and argv digest. In the same `BEGIN IMMEDIATE` transaction that inserts the one-shot release intent, it marks the reservation converted and stores the reservation ID on the intent. This closes the split-transaction conversion gap. There is no reservation-free legacy authorization path: every release intent must be converted atomically from its durable pre-create reservation.

Recovery APIs now include `mark_execution_provisioning_reconciliation_required(...)`, `get_execution_provisioning_reservation(...)`, and `list_unresolved_execution_provisioning_reservations(...)`. The gate Docker command builder now requires the exact `com.yuki.execution-reservation` label alongside the existing ownership labels. `DockerGateContainerClient.find_containers_by_reservation(...)` performs an all-state, no-truncation Docker label query and accepts only unique full 64-character daemon IDs; daemon errors, oversized output, malformed IDs, duplicates, and excessive matches fail closed. `inspect_reservation_container(...)` then inspects a supplied exact ID and verifies that the daemon's config carries the exact reservation label. Discovery deliberately returns the full match set: recovery must leave zero/multiple/unknown results unresolved rather than choosing one. `finalize_absent_execution_provisioning_reservation(...)` is deliberately fail-closed and always rejects finalization until a durable create-owner fencing protocol is implemented. This prevents a caller-supplied zero-match or exact-ID-cleanup assertion from terminalizing a reservation while an earlier create request may still complete. The store does not query Docker or independently validate daemon evidence.

The recovery primitive enumerates one reservation and queries Docker by the
exact reservation label. It may remove a container only after a trusted
verifier validates the complete immutable daemon-owned identity/configuration,
then removes by the returned full daemon ID and verifies absence. A zero-match
lookup is **not by itself proof that create cannot still complete**: Docker
create may be in flight while a concurrent recovery scan observes no object.
Therefore neither a zero-match lookup nor exact-ID cleanup followed by a
zero-match lookup may finalize the reservation until a supervisor-owned
single-writer/fencing protocol proves that the create attempt has terminated
(or its owner has been fenced and cannot issue/complete another create),
followed by a fresh exact-label lookup. The current recovery helper does not
establish that precondition: it leaves zero-match, disappeared-container, and
post-cleanup cases in reconciliation-required state, and must not be run
concurrently with provisioning. It is manual cleanup scaffolding, not a safe
independent recovery loop.
Multiple matches, malformed inspect data, or an unavailable daemon remain
unresolved. No recovery path may guess by name or start/release a container.
A production recovery loop must enumerate all unresolved reservations, apply
bounded retries, persist incident evidence, and be restart-safe. Fault-injection
coverage is still required for concurrent create/recovery, owner crash and
fencing, crashes before create, after daemon create but before response, after
response but before inspect, after inspect but before identity binding, and
during reservation-to-release-intent conversion.

## Authorization linearization and revocation semantics

SQLite cannot atomically commit a database transaction and deliver bytes over a
Unix socket. Holding a write transaction while invoking a socket callback does
not solve the crash window: the process can deliver the token and crash before
the transaction commits, leaving the database unable to distinguish delivered
from undelivered authorization.

Use a durable, one-shot release-intent record instead. The exact schema and
migration must be reviewed before implementation. At minimum, the record binds:

- a cryptographically random release-intent ID;
- task ID, task version, lease owner and lease-session hash;
- approving actor and approving-session hash (or an explicit no-approval
  policy decision);
- request digest, execution-spec ID and execution-spec digest;
- immutable image digest and a digest of the exact argv;
- daemon-assigned container ID and the verified gate process identity;
- creation time, state, and bounded failure/reconciliation metadata.

The state machine is:

1. `prepared`: container exists in the waiting state; daemon configuration
   and identity evidence have been checked; no authorization is issued.
2. `authorized`: one SQLite `BEGIN IMMEDIATE` transaction revalidates lease,
   worker session, parent session, approval digest, active approving session,
   live task state/lease and immutable spec binding (the reservation version is an audit snapshot, not a release-time CAS), then inserts the unique
   one-shot release intent and commits.
3. `delivering`: the supervisor attempts the one-shot socket delivery for that
   exact intent. No new intent or retry token may be minted for an ambiguous
   delivery.
4. `released`: delivery was acknowledged and the exact prepared argv's exec
   transition was observed.
5. `running`: bounded execution monitoring is active; lease, session,
   approval revocation, cancellation and budgets are monitored.
6. `terminal`: result, cancellation/failure reason, and cleanup evidence have
   been durably recorded.

The commit that creates the `authorized` intent is the authorization
linearization point. A revocation transaction that commits first prevents
intent creation. If the authorization intent commits first, authorization has
already won that race; a later revocation must trigger cancellation and cleanup.
This ordering must be explicit in operator-facing policy and audit events.

A crash after intent commit but before delivery, or during delivery, is
**ambiguous**. Recovery must not replay the token or silently create a second
intent. It must treat the execution as potentially authorized, terminate/remove
the exact daemon-assigned container ID, verify daemon absence, persist
reconciliation evidence, and leave the task failed/interrupted for explicit
operator handling. If daemon state cannot be established, retain an
unreconciled security incident and keep execution disabled.

## Implemented store foundation

The current branch adds `execution_release_intents` and
`WorkflowRunStore.create_execution_release_intent(...)`. The operation:

- uses `BEGIN IMMEDIATE` on the workflow/worker registry database;
- requires a running task, unexpired lease owner, and current worker-session
  hash; task versions may advance during provisioning due to heartbeats or
  lifecycle events, so the reservation's version is an audit snapshot rather
  than a release-time equality fence;
- validates a fresh parent session for specialist pool child workers;
- requires an account-owned task and exact persisted execution-spec ID/digest
  with matching owner and verified stored digest;
- validates request-bound approval and, in strict mode, the active approving
  session in the same transaction;
- binds image digest, canonical argv JSON/digest, daemon container ID and
  positive gate PID;
- creates at most one intent per task and refuses a duplicate.

The store tests cover successful binding, duplicate intent rejection,
approval-session revocation ordering, worker-session replacement, CAS lifecycle
transitions, evidence requirements, reconciliation listing, and atomic task
interruption after verified cleanup. Gate-session tests also cover the
transport timeout boundary. These tests
are committed but must pass CI before this foundation is considered verified.

The store additionally exposes
`finalize_reconciled_execution_intent(...)`. Given caller-supplied evidence of
exact-ID cleanup and daemon absence, it can atomically close a
`reconciliation_required` release intent and interrupt the task. This is a
separate post-authorization recovery path; the method persists caller
assertions and does not independently inspect Docker. For pre-authorization
provisioning, `finalize_absent_execution_provisioning_reservation(...)` is
currently disabled and always raises until durable create-owner fencing exists.

The store also exposes `get_execution_release_intent(...)`,
`transition_execution_release_intent(...)`, and
`list_reconciliation_required_execution_intents(...)`. Transitions are
compare-and-swap guarded and append ordered evidence in the same transaction.
The store enforces acknowledgement plus observed exec before `released`,
monitor-start evidence before `running`, and result-recorded plus verified
daemon absence before a normal `terminal` transition. A reconciliation-required
intent can become terminal only with explicit cleanup verification and
`daemon_absent=true`. These are caller-supplied evidence assertions, not
independent Docker verification.

This is deliberately only the authorization-intent persistence boundary. It
does not prove that the supplied container/PID/argv came from a real verified
gate preparation; the future supervisor must establish that evidence before
calling the store API. It also does not send a token, independently observe exec, monitor the process, clean
up Docker, or discover/reconcile crashes. It can atomically finalize a
reconciliation only after a separate trusted caller has verified cleanup. Lifecycle transition APIs only persist the
supervisor's evidence assertions. The
specialist worker still uses its existing direct sandbox-executor call.

## Transactional validation requirements

The store operation that creates a release intent must use the same SQLite
database as `workflow_runs`, `automation_workers`, and (when strict approval
sessions are required) `auth_sessions`. It must run under `BEGIN IMMEDIATE`
and validate all relevant rows in that one transaction. It must not invoke
Docker, wait for a process, perform network I/O, or deliver the socket token
while holding the database lock.

The operation must reject:

- missing task, non-running state, expired lease, wrong lease owner, or stale
  worker-session hash; task version equality is not required at release time.
- missing/mismatched worker session, stale worker heartbeat, or stale parent
  session for a child worker;
- missing approval, mismatched approval/request digest, revoked/expired
  approving session, or missing `auth_sessions` table under strict mode;
- missing/corrupt execution spec, owner mismatch, or digest mismatch;
- duplicate release intents or a task whose execution has already crossed
  the one-shot release boundary.

A store-level intent record is not itself proof that a token reached the gate.
The supervisor must record delivery acknowledgement and exec observation as
separate lifecycle evidence. The gate transport's peer-credential and process
identity checks remain mandatory.

## Supervisor ownership and cleanup

A single supervisor invocation owns the private gate directory, authorization
session, Docker container identity, monitoring loop, cancellation path and
cleanup attempt. Ownership transfers must be explicit and durable; no worker
or second supervisor may infer ownership from a generated container name.

- Create and inspect the waiting container before release. The gate
  container has no interactive stdin, TTY or stdin attachment; its only
  authorization channel is the private Unix socket. Verify the exact
  `/workspace` working directory, bounded `noexec,nosuid,nodev` `/tmp` tmpfs,
  disabled Docker init wrapper, one-shot auto-removal setting, and all other
  daemon-reported isolation/resource fields before starting it.
- Bind the daemon-assigned full container ID and validated daemon inspect PID
  to the gate identity binder.
- Verify host PID, UID, process start time and recognized Docker cgroup
  identity; these are host evidence, not cryptographic attestation.
- Release only the exact prepared task/worker/spec/image/container tuple and
  exact argv.
- Observe the authorized exec transition before treating the task as released.
- Monitor lease, worker and parent sessions, approval revocation, operator
  cancellation, wall-clock deadline, memory/CPU/process limits and output cap.
- Remove only by the exact daemon-assigned container ID. Verify daemon absence;
  never fall back to generated-name cleanup.
- Persist bounded lifecycle evidence for every transition and every ambiguous
  or failed cleanup.

## Required tests before worker integration

Unit and concurrency tests must cover:

- approval revocation committing before release-intent creation;
- release-intent creation committing before approval revocation;
- worker-session replacement and parent-session expiry at the release boundary;
- lease expiry, lease-owner replacement, and heartbeat/lifecycle version
  changes during provisioning;
- approval digest mutation, revoked/expired session, and missing strict-mode
  session table;
- immutable spec owner/digest mismatch and argv/image/container mismatch;
- duplicate intent, replay, and attempted second release;
- process crash at each state transition, especially after intent commit and
  before/during socket delivery;
- daemon disconnect and ambiguous create/start/inspect/remove outcomes;
- cancellation and bounded cleanup after post-authorization revocation;
- lifecycle journal write failure and restart reconciliation;
- real Docker integration for the supported rootful/no-user-namespace mode.

Only after these contracts and tests pass may the specialist worker be wired
through the supervisor. Until then, the direct
`sandbox_executor.execute_authorized_task(...)` path remains a known
architectural gap and must not be described as protected by the execution gate.
Execution remains disabled pending independent security acceptance.

A recovery orchestration primitive now exists in `core/execution_gate_provisioning_recovery.py`. `recover_provisioning_reservation(...)` loads the durable reservation and performs exact-label discovery. Zero matches, multiple matches, daemon lookup errors, disappearance between list and inspect, and unverified post-cleanup discovery all remain in `reconciliation_required`. A single waiting container may be removed only by its full daemon-assigned ID and only after a trusted supervisor-owned `verify_identity` callback returns the literal boolean `True`. Even after exact-ID removal and a fresh zero-match lookup, the reservation remains unresolved: those observations do not fence an in-flight or concurrent create request. The current helper never finalizes provisioning absence.

This is orchestration scaffolding, not a completed trusted supervisor. The callback is a mandatory trust boundary and must validate the entire immutable create contract, including digest-pinned image, all labels, fixed gate entrypoint/command, mounts, user, isolation controls, resource limits, and waiting-gate state. No production verifier is wired yet, so this primitive must not be invoked with an ad-hoc predicate or connected to the worker. Its store evidence remains caller-supplied and must be backed by the Docker client result. A future implementation may finalize only after a supervisor-owned single-writer/fencing protocol proves that the create attempt has terminated or its owner cannot issue or complete another create, followed by fresh exact-label reconciliation.
