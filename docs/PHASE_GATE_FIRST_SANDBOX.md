# Gate-first sandbox execution: implementation gate

## Decision

The gate-first Docker executor is not an enabled execution backend. The orchestration prototype must not be treated as production-ready until the trusted gate executable and host authorization protocol exist and are independently tested.

The Docker lifecycle client and post-execution monitor are low-level components only. They do not authorize a workload, prove that an approved process ran, or provide a complete security boundary. `SandboxExecutionProfile` and `SandboxExecutionResult` are contracts, not an execution backend or security attestation. There is no direct-command fallback.

## Missing prerequisites

The executor imports two absent security-critical components: `core.execution_gate_session` and `core.execution_gate_docker`. Repository history and tree contain no gate executable, protocol implementation, or protocol specification. Implementing a host session without a gate peer would simulate authorization and could mislabel an unverified process as approved. A stub that merely makes imports succeed is not acceptable.

## Protocol requirements before implementation

A reviewed protocol ADR and threat model must define:

1. Trusted gate executable and image identity pinned by immutable digest.
2. Fresh, single-use challenge binding host session, immutable container ID, task/run ID, execution-spec digest, policy digest, and gate instance.
3. Authenticated peer identity using OS-enforced credentials or an equivalently strong mechanism; a path or self-reported PID is insufficient.
4. Authorization ordering: attach the process observer before releasing authorization; no workload may launch before authenticated authorization.
5. Exec evidence that proves the actual process transition and executable identity; Docker start or socket success alone is not proof.
6. Replay, substitution, cross-container, cross-task, malformed, and out-of-order message rejection.
7. Explicit bounds for handshake, execution, logs, output, cancellation, lease loss, and cleanup.
8. Fail-closed handling for daemon errors, OOM, observer loss, protocol errors, and uncertain termination.
9. Bounded audit receipts containing identifiers and digests, never prompts, secrets, environment values, or raw authorization material.
10. Adversarial tests for replay, peer spoofing, container substitution, early exec, observer/cancellation races, OOM, output overflow, daemon interruption, and cleanup failure.

The transport and wire format are intentionally unspecified until the threat model is reviewed.

## PostgreSQL migration follow-up

The PostgreSQL conversation adapter currently performs idempotent inline schema initialization; versioned migrations are not implemented. Before adding a migration runner:

- review the full current schema and capture it as a real baseline migration;
- define database roles, transaction boundaries, advisory locking, and safe adoption of existing databases;
- define checksum/history drift, upgrade, rollback, and interrupted-migration behavior;
- test supported PostgreSQL versions with a real database service;
- wire the adapter to the runner and document backup/deployment procedures.

Do not invent empty migrations to satisfy an unsupported fixed-count test.

## Release status

Gate-first sandbox execution remains blocked and must not be advertised as production-ready. PostgreSQL versioned migrations remain unimplemented. Neither is a release-readiness claim.

## Existing host lifecycle components: reuse boundary and remaining gap

The repository already has two host-side lifecycle patterns, but neither is a general sandbox execution supervisor:

- `automation.worker_process_manager.WorkerProcessManager` manages explicitly injected specialist worker processes. It provides readiness, cooperative stop, bounded join, and retains a still-live process handle after a stop timeout. It does not create or verify containers, and a cooperative stop is not forced termination.
- `automation.recovery_sandbox_supervisor.ContainerRuntimeRecoverySupervisor` discovers recovery containers by exact worker/lease/run labels, checks their configured image, stops matching running containers, re-queries runtime state, and requires an injected host process checker before signing a termination receipt. Its HMAC receipt is only as trustworthy as the host key custody and process-checker implementation. This recovery-specific adapter must not be reused as an execution launcher or treated as proof of isolation.

The recovery supervisor's inspect response handling now rejects duplicate JSON object keys and limits accepted UTF-8 inspect output to 256 KiB before parsing. This is a parser/processing bound, not a hard bound on subprocess memory consumption: the current `subprocess.run(capture_output=True)` interface captures output before the size check. A future production adapter must use bounded streaming capture or a Docker API transport with explicit response-size limits to enforce a memory bound at collection time.

The generic sandbox path remains contracts and diagnostics only: `SandboxExecutionProfile` and `SandboxExecutionResult` define request/result shapes, `build_docker_argv` constructs arguments, and Docker/Linux evidence parsers report diagnostic observations. There is no generic host-owned launch/monitor/kill/cleanup adapter, no supervisor-derived immutable container/process identity contract, and no durable cleanup receipt for sandbox workloads. Do not wire the recovery-specific supervisor into this path. Keep untrusted workload execution disabled until a dedicated adapter has independently reviewed launch identity, cancellation escalation, daemon/supervisor crash recovery, process-tree termination, cleanup verification, and bounded output collection.

## Sandbox lifecycle contract (implemented; no runtime adapter)

`core/sandbox_lifecycle.py` now defines immutable host-supervisor identity, per-attempt identity, a lifecycle projection, and a fail-closed transition function. It binds owner/spec/image/workspace/manifest digests to one attempt; binds the full container ID and PID plus process start-time once observed; rejects identity substitution and state regression; and makes `cleanup_unknown` terminal. It can create only a `requested` record from a validated execution profile. It does not launch a container, signal a process, persist lifecycle state, verify host observations, or create a cleanup attestation.

The contract is deliberately separate from the recovery-container supervisor. The next implementation must add durable attempt journaling and a trusted host adapter, then bind independently collected container/process observations and cleanup verification to these immutable identities. Until then, these contracts are validation scaffolding, not an execution capability.

## Durable sandbox lifecycle journal

`core/sandbox_lifecycle_store.py` adds a private SQLite journal for lifecycle records. It uses owner-scoped reads, idempotent creation for an exact attempt identity, `BEGIN IMMEDIATE` transitions, expected-version fencing, immutable runtime identity inherited from the lifecycle contract, record-digest validation, and an append-only hash-chained event sequence. A stale coordinator cannot overwrite a newer transition; an attempt ID cannot be rebound to another owner or identity.

The journal is not an authorization service. Its hash chain detects accidental or unsophisticated record alteration but is not tamper-proof against an attacker who can rewrite the database and recompute the chain. Verified reads now bind the final event's record digest to the current lifecycle projection and reject owner/attempt mismatches; callers that need to trust a persisted projection must use `get_verified()` rather than the unverified convenience read. Version fencing remains necessary because a verified snapshot can become stale immediately after it is read. It does not prove that a recorded process/container exists, and it does not independently establish cleanup. Only a trusted host adapter may advance observed runtime states, and that adapter is still not implemented. The journal currently has no retention/compaction policy or external immutable audit export.

### Recovery candidate discovery (implemented; reconciliation still absent)

`SandboxLifecycleStore.list_recovery_candidates()` now enumerates bounded, owner- and supervisor-scoped attempts that have not reached `cleanup_verified` or `cleanup_unknown`. Each returned snapshot is verified against its event chain in one SQLite read transaction. The result flags whether the attempt was created under a different host boot ID.

This is discovery only. It does not inspect or stop containers, signal PIDs, change lifecycle state, or attest cleanup. A prior-boot PID and process-start-time pair must be treated as stale and must never be signalled; the trusted host adapter must rediscover the exact runtime by immutable container identity and host-owned labels, then independently establish process identity on the current boot. A candidate can also become stale immediately after the read transaction, so every later state change still requires fresh observations and expected-version fencing.

`core/sandbox_host_identity.py` adds a read-only Linux observer for the kernel boot ID and `/proc/<pid>/stat` start-time ticks. It parses the process `comm` field using its final closing parenthesis, checks an expected start time to detect PID reuse, and reads the boot ID again to reject a reboot racing the observation. It does not signal processes, inspect descendants, pin a process handle, prevent exit/reuse after observation, or prove cleanup. It is a primitive for a future trusted supervisor, not the missing supervisor itself.


### Bounded process-tree observation (implemented; reconciliation still absent)

`core/sandbox_process_tree.py` adds a read-only Linux process-table snapshot. It bounds the number of numeric procfs entries considered, the bytes read from each `stat` file, and the aggregate stat bytes. It parses PPID and start-time ticks while handling process names containing parentheses. The snapshot records the host boot ID and explicitly marks itself incomplete when a process disappears, a stat record is malformed, or a scan limit is reached. Descendant enumeration is over observed records only.

An incomplete snapshot is never evidence that a descendant is absent. Even a complete snapshot is only a point-in-time observation: it does not pin process handles, prevent PID reuse, prove ancestry remains unchanged, or establish termination. This module does not signal, launch, or authorize processes. A future trusted supervisor must bind each action to fresh process identities and an authenticated execution-gate protocol; untrusted workload execution remains disabled.

The process-tree observer also exposes a strict correlation helper. It accepts
only a complete bounded scan from the expected host boot and requires the exact
root PID plus expected start-time ticks before returning observed descendants.
This rejects stale root identities and incomplete scans; it does not make procfs
enumeration atomic. A process may exit, be reparented, or be replaced while or
after the scan. The correlation is read-only diagnostic data, not a pidfd,
authorization decision, signal target, or cleanup proof. No process signaling
or execution path is enabled by this helper.

The process-table scan treats numeric entries that are not real directories
(with symlink following disabled) as unreadable rather than traversing them.
Its NUL-byte guard rejects malformed stat payloads. The snapshot's
`complete` flag means all eligible entries observed during the directory
enumeration were read and parsed within configured bounds; it cannot detect
processes created after enumeration or make the scan atomic. It must not be
interpreted as proof that no unobserved descendant exists.

### Read-only Docker identity observer (implemented; daemon trust still absent)

`core/sandbox_docker_observer.py` adds bounded parsers for full container-ID
listings and exact inspect records. It rejects abbreviated/duplicate IDs,
duplicate JSON keys, oversized payloads, record-set substitution, missing or
mismatched host-provisioned labels, configured image-reference mismatch, and
content image-ID mismatch. The expected content image ID must be supplied by
trusted host provisioning independently of the inspect response; comparing
the daemon's reported image ID with that pin is stronger than checking only
`Config.Image`, but it still does not authenticate the daemon or prove that
the running container uses those bytes.

This is a parser/reconciliation primitive, not a runtime client. It does not
invoke Docker, establish socket ownership, verify TLS or peer credentials,
launch or stop containers, or authorize workload execution. The accepted
payload limit is a parser bound only; a future collector must enforce limits
while streaming from the runtime, before buffering the complete response.
No container operation or untrusted execution path is enabled.

### Bounded host command collection (implemented; not yet wired to Docker)

`core/sandbox_command_collector.py` adds a POSIX-only host probe collector.
It requires an absolute executable path present in an explicit allowlist,
uses an argv vector with no shell, an empty/explicitly sanitized environment,
`stdin=DEVNULL`, `close_fds`, and a fresh process group. Stdout and stderr
are drained concurrently with nonblocking reads; one combined byte budget is
enforced during collection. A deadline covers collection and process exit.
Timeout, output overflow, or collector failure triggers process-group SIGKILL
and bounded wait/pipe cleanup. After the direct probe exits, residual members
of its private process group are also terminated so a helper that closed its
inherited pipes is not silently left behind. Nonzero exit is a typed failure,
not a partial success.

The generic environment deliberately excludes Docker endpoint and context
variables. A future Docker adapter must define and authenticate one trusted
daemon endpoint rather than inherit CLI context selection. This collector is
for trusted host probes only: it is not a sandbox, does not authenticate the
binary or daemon, and process-group termination is not proof that a hostile
descendant which deliberately escaped the group is gone. The executable must
therefore be a host-owned trusted binary. The module is not yet connected to
the Docker observer or any lifecycle state transition. No workload execution
is enabled.

### Explicit read-only Docker runtime adapter (implemented; diagnostic only)

`core/sandbox_docker_runtime.py` now composes the bounded collector with
container listing and inspect parsing. It requires host-provisioned absolute
Docker executable, Unix socket, and private empty CLI-config paths; expected
socket UID/GID and config-owner UID; a root-owned, non-group/world-writable
Docker executable; a socket with exact owner/group and no world permissions;
and an empty config directory owned by the effective runtime UID with no
group/world access. Every endpoint parent directory must be a real directory
(not a symlink), root-owned, and not group/world-writable. The adapter supplies Docker's global `--config` and
explicit `--host unix://...` options, passes no Docker endpoint/context
environment variables, filters by exact host-owned labels, requires the
listing to equal the complete expected container-ID set, then inspects only
those full IDs. It issues only `ps` and `inspect`.

This is still not daemon authentication. Filesystem metadata preflight does
not authenticate the peer at connect time and has a check/connect race; a
compromised root host or Docker daemon can fabricate inspect data. The
independent image content-ID pin must originate in trusted host provisioning.
The adapter is not wired to lifecycle transitions, does not stop/start or
signal containers, and grants no execution authorization. The collector's
streaming byte budget bounds captured stdout/stderr, while the parser imposes
its own stricter JSON limit. This remains a diagnostic observer, not proof of
isolation or cleanup.
