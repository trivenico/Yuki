# Gate-first Docker executor orchestration

`GateFirstDockerSandboxExecutor` is an opt-in orchestration boundary separate
from the existing `DockerSandboxExecutor`. It composes the existing gate
authorization session, gate-only Docker create/start/remove client, trusted
supervisor collector, and an operator-provided post-exec monitor.

## Ordered lifecycle

1. Validate the running task lease, registered execution spec, profile and
   sandbox budget before creating resources.
2. Create a fresh mode-0700 directory under a service-owned mode-0700 root.
3. Open a fresh `ExecutionGateAuthorizationSession` before Docker create.
4. Build a gate-only create argv with the session's fixed socket path and
   immutable startup arguments. The task command is not included in create.
5. Create and start the gate container using its full daemon-assigned ID.
6. Construct the trusted supervisor collector with the session's identity
   binder and one-shot releaser. The collector validates labels, image digest,
   resource limits, live evidence and stable PID before releasing the gate.
7. Require the session to observe the same PID transition to the exact pinned
   argv. Only then invoke the required post-exec monitor.
8. Close the authorization session, remove the container by its unique name,
   and remove the private directory on every outcome. Cleanup uncertainty is a
   hard failure requiring operator reconciliation.

There is no fallback to the direct executor.

## Mandatory deployment contract

The injected `supervisor_collector_factory` must return a collector configured
with the operator-owned Docker Engine API, release publisher, host evidence
builder, host identity provider and owner resolver. It must preserve the
collector's default release-provenance requirements.

The injected `post_exec_monitor` is mandatory. It must monitor the exact
created container and enforce bounded stdout/stderr capture, wall-clock
deadline, cancellation and lease-loss handling, process/container exit
observation, and return a `SandboxExecutionResult` whose container ID matches
the created daemon ID. It must not execute a command, restart a container, or
fall back to direct execution. The orchestrator independently removes the
container in its `finally` path.

## Not yet production-enabled

This orchestration layer is an integration seam, not a claim of production
readiness. No production worker-service factory is wired to instantiate it.
The concrete post-exec Docker monitor still needs implementation and tests.
Rootless/user-namespace bind-mount ownership, socket access and SO_PEERCRED UID
mapping remain unvalidated against real Docker deployments. The new tests are
regression tests only and have not been executed in this environment. Do not
enable this path in production until monitor integration, real Docker
integration tests, exact-head CI and security review succeed.


## Built-in post-exec monitor

The executor now defaults to `DockerGatePostExecMonitor`. After the session has
observed the gate PID become the exact pinned argv, the monitor polls Docker
inspect for the same full container ID until exit, cancellation/lease loss, or
the policy deadline. It rejects malformed inspect responses and invalid exit
codes, then retrieves container stdout/stderr only after exit. Captured output
is capped at 64 KiB combined (or the lower policy ceiling); exceeding the
ceiling is reported as truncated and the orchestrator fails the task. The
monitor never starts or execs a process. The outer executor remains responsible
for final container and private-directory cleanup.

This uses bounded Docker CLI calls and is a first integration implementation,
not yet a production claim. It requires real Docker validation for daemon
inspect/log behavior, cancellation races, OOM and timeout handling. It does not
yet stream output while a task is running; output is collected after exit.


## Live output streaming

The post-exec monitor now starts `docker logs --follow` for the exact daemon
container ID and drains stdout/stderr concurrently while the workload runs.
Combined retained output is bounded by the lower of the monitor and sandbox
policy ceilings. Once the ceiling is exceeded, the log follower is stopped and
the workload container is removed; the result is marked truncated and the
executor fails the task. The same follower loop checks cancellation/lease
status and the wall-clock deadline, terminating the workload on cancellation,
lease-check errors, timeout, or output overflow. After normal log-stream
completion, a final inspect verifies the exact full container ID, stopped state,
OOM flag and exit code.

The log follower itself uses a process group and bounded termination grace.
This is still subject to real Docker integration testing, especially CLI
stream termination semantics, daemon disconnects, and PID/cgroup cleanup. It
does not replace the independent outer finally cleanup.


## Specialist worker integration seam

`GateFirstSandboxExecutorAdapter` implements the specialist worker's
`execute_authorized_task()` protocol. It rechecks the task's registered spec,
worker lease and `task:sandbox:execute` authorization before allocating gate
resources, forwards the worker's lease/cancellation predicate, and never falls
back to the direct executor. The gate-first executor publishes
`task.sandbox.started` only after the collector returns from the session's
exact-argv exec observation; completion/cancellation/failure status is then
reported through the existing lifecycle callback.

`build_registered_specialist_worker()` now accepts explicit
`sandbox_executor` and `sandbox_profiles` injection. An operator-controlled
factory can pass a `GateFirstSandboxExecutorAdapter` there while preserving
the current default (no sandbox executor). This is an integration seam, not a
complete deployment factory: Docker Engine API credentials, trusted host
evidence builder, owner resolver, identity providers, rootless/user-namespace
mapping and release publisher still require operator-owned composition and
real-host validation. Gate-first remains opt-in and is not automatically
enabled by the worker service.


## Worker-service deployment mode

The dedicated worker service accepts
`YUKI_SANDBOX_EXECUTION_MODE=direct|gate_first`. The default remains
`direct` for backward compatibility; operators must explicitly select
`gate_first` to enforce the gated path. In gate-first mode, the service
validates the complete returned `SpecialistWorkerSupervisor` before installing
signal handlers, registering workers or claiming tasks. Every registered
worker must use `GateFirstSandboxExecutorAdapter` and have a non-empty,
spec-ID-keyed immutable sandbox profile registry. A mixed supervisor, direct
executor, missing profile, malformed profile mapping or wrong factory return
type aborts startup. There is no fallback.

The operator-supplied `YUKI_WORKER_SUPERVISOR_FACTORY` remains responsible for
constructing the concrete Docker Engine API client, trusted host identity and
evidence providers, release publisher, gate-first executor, adapter, profiles,
worker registry and supervisor. This repository now validates the resulting
composition but does not invent deployment-specific host credentials or
evidence providers. Keep this factory in a root/service-managed module path,
not a task workspace or user-writable directory.

Example service environment:

```ini
YUKI_WORKER_SUPERVISOR_FACTORY=yuki_deployment.worker:create_supervisor
YUKI_SANDBOX_EXECUTION_MODE=gate_first
```

The existing Docker/rootless/user-namespace and live-host integration checks
remain mandatory before enabling this mode in production.


## Host preflight is mandatory for gate-first startup

`GateFirstDockerSandboxExecutor` now accepts an operator-owned `host_preflight` callback. The gate-first supervisor validator invokes `validate_deployment_host()` for every registered executor before the worker service starts. Missing callbacks, callback exceptions, incomplete reports, or a report whose service UID / canonical Docker executable differs from the executor abort startup.

`core.gate_first_host_preflight` provides the host-side validation building block. It checks Linux-only operation, a pinned SHA-256 identity for the Docker executable, executable ownership and write permissions, a local service-owned Docker Unix socket, a private service-owned gate directory, procfs mount/visibility and the worker's UID map. It also requires two explicit operator verifiers to return literal `True`: one for the actual Docker user-namespace / bind-mount / peer-credential UID mapping, and one for release publisher ownership, immutable record-store ownership and key custody.

The preflight deliberately does not guess rootless mappings from the worker's `/proc/self/uid_map`, infer publisher trust from a callable's name, or claim hardware attestation. The operator factory must compose the trusted callbacks against the actual daemon and publisher configuration. The preflight report is an internal startup gate, not a cryptographic attestation document.

This is still not permission to enable gate-first in production: run the new regression tests, exact-head CI, security review, and real Docker integration tests for the supported rootful/rootless deployment modes first.


## Concrete operator composition factory

`core.gate_first_deployment_factory.build_gate_first_sandbox_executor()` now wires the existing read-only `DockerEngineAPI`, bounded `DockerGateContainerClient`, `DockerEngineSupervisorCollector`, and `GateFirstDockerSandboxExecutor` into one executor. The operator must pass explicit trusted callbacks for host identity, task-owner binding, runtime evidence, immutable release-record publication, gate PID/UID resolution, exact exec observation, user-namespace mapping, publisher/key/store ownership, observer configuration, procfs visibility, and Linux capability validation. There are no insecure callback defaults.

The factory validates callback presence before constructing Docker clients. It creates no worker, listener, container, or background thread. Its mandatory `host_preflight` runs when `validate_gate_first_supervisor()` validates the configured workers, before the service starts worker registration or task claims. The caller still builds each worker with `GateFirstSandboxExecutorAdapter` and a non-empty immutable spec-to-profile mapping. The factory does not grant agent capabilities, approve tasks, or activate gate-first mode on its own.

The factory intentionally accepts the already-reviewed `RuntimeEnvironmentEvidence` builder and release publisher rather than silently guessing a host observer or key-store implementation. The deployment's operator-owned verifier callbacks must inspect the real daemon configuration and publisher/key custody; returning literal `True` without checking those facts defeats the security boundary.


## Registered specialist worker integration

`automation.specialist_worker_factory.build_gate_first_registered_specialist_worker()` is the dedicated construction path for gate-first workers. It requires an actual `GateFirstDockerSandboxExecutor` and a non-empty, bounded mapping of immutable sandbox profiles keyed by their exact `spec_id`; it creates the `GateFirstSandboxExecutorAdapter` itself and delegates the existing registry, provider, role and permission checks to `build_registered_specialist_worker()`. Callers cannot override the adapter or profile arguments through the generic options.

The specialist worker's bounded parallel pool now propagates the configured sandbox executor and immutable profile registry to each child worker. Child workers retain their own lease owner and durable registry session; the adapter still validates the task lease against that child identity before authorization or container creation. This prevents parallel execution from silently dropping the gate-first path (previously it failed closed because child workers lacked profiles/executor).

The supervisor still performs host preflight before calling `run_until_shutdown()`, and the normal worker task path still checks the persisted execution-spec digest, owner, requested capabilities, task lease, and `task:sandbox:execute` authorization before invoking the adapter. These changes wire construction and parallel propagation; they do not replace runtime policy or host integration testing.


## Terminal lifecycle audit on execution failure

Once the executor has successfully emitted `task.sandbox.started` after same-PID exact-argv exec observation, it now attempts exactly one terminal lifecycle event. A normal monitor result records completed, failed, or cancelled as appropriate. If cancellation is observed immediately after release, or the post-exec monitor raises/returns invalid evidence, the executor attempts a failed/cancelled terminal event with no untrusted result payload before cleanup. A terminal-event callback failure remains fail-closed and is surfaced as an audit failure; the executor does not silently claim a complete lifecycle. The event uses the same daemon-assigned container ID as the start event.


## Task-lease loss during a live sandbox

The specialist worker supplies a cancellation predicate that returns true when its task lease heartbeat has failed, the task is no longer running/owned by that worker, the lease expiry cannot be parsed or has elapsed, or the registered worker session guard cannot prove current ownership. The gate-first executor checks cancellation before container creation, after the gate release, and passes the predicate into the bounded post-exec monitor. A live monitor must stop/remove the container when cancellation is observed. The worker discards any returned sandbox output after cancellation and does not complete the task. A regression test now forces lease renewal failure during a sandbox run and asserts cancellation plus the `started`/`cancelled` audit pair, with no committed result.


## Registered worker-session revocation during sandbox execution

The specialist worker's sandbox cancellation predicate synchronously validates its registered worker session, in addition to checking task state, lease owner, lease expiry, and task-lease heartbeat failure. Replacing the worker registration invalidates the old session; the old worker must therefore signal cancellation to its live sandbox and discard its output. The old session is also forbidden from appending a terminal lifecycle event after revocation. In that case the already-recorded `task.sandbox.started` event remains, terminal audit append fails closed, and the executor must still terminate and clean up the container before returning the failure. A worker-level regression test exercises replacement after sandbox start and verifies cancellation, stale-session audit fencing, and absence of committed output. This test uses a controlled sandbox double; real daemon process termination remains subject to Docker integration testing.


## Parallel child-session revocation

Each registered parallel child has a distinct registry session and a guard that verifies both the parent session and that child's own session. Replacing a child registration while its sandbox is active must trip the child's cancellation predicate even when the parent remains current. The child must stop its sandbox and stale-session lifecycle writes must be rejected. A regression test replaces the discovered child registration during execution and verifies the child stops, no terminal event is appended by the stale session, and no result is committed. This is a controlled sandbox test, not proof of Docker process termination.


## Process-level Docker log follower regression coverage

The Docker lifecycle tests now execute a controlled fake Docker CLI as a real subprocess for the `logs --follow` path. They exercise process-group termination on cancellation and deadline expiry, plus live output-ceiling enforcement, and assert retained output never exceeds the configured bound. These tests cover the host-side follower mechanics and child-process cleanup; they do not contact a Docker daemon or prove daemon-side container termination. Real rootful and rootless daemon integration remains a separate deployment-gated requirement.


The executor validates the complete lexical ancestry of the configured private
directory root before creating per-task directories. Every component must be a
real directory rather than a symlink; writable ancestors are rejected except
root-owned sticky directories such as `/tmp`. The root itself must be owned by
the worker service and mode 0700 or stricter. Per-task directories are created
with exclusive `mkdtemp` allocation beneath that protected root. This reduces
path substitution risk from other local users, but does not defend against a
compromised process running as the same service UID or replace real daemon
mount and user-namespace integration tests.


## Host workspace path and identity evidence

The executor validates every lexical component of the workspace path before
building the Docker bind mount. Components must be real directories, owned by
root or the service UID, and not group/world writable; root-owned sticky
ancestors such as `/tmp` are the only writable-ancestor exception. The host
boundary observer independently applies the same ownership, directory, and
writable-ancestor checks to both the approved root and the daemon-reported
workspace source.

Supervisor runtime snapshots must carry the host PID, that process's
start-time ticks, and the Docker restart count. Snapshots from containers with
any restart are rejected; callers must collect fresh evidence for a newly
created container identity. The snapshot verifier remains responsible for
authenticating these fields against the live host/container control plane.

The observer reads Linux `/proc/<pid>/stat` start-time (field 22) before
and after collection. If the process start-time changes, collection fails closed;
this detects PID recycling during the observation window. It is a process-lifetime
consistency check, not cryptographic process attestation.

Before publishing host boundary measurements, the observer also follows
`/proc/<container-host-pid>/root/workspace` and compares its device/inode
identity with the canonical Docker-reported host bind source. This checks the
directory object visible through the live container process root, not only the
daemon's source pathname. If procfs access or either identity is unavailable,
or the objects differ, evidence collection fails closed.

Runtime evidence distinguishes the approved-root identity from the actual
workspace directory identity. Each identity is a SHA-256 digest over the
canonical path plus the filesystem device and inode observed at collection
time. Replacing the workspace directory at the same pathname therefore
changes the observed workspace identity.

These checks are still point-in-time observations. They do not pin a directory
file descriptor across Docker daemon bind-mount resolution, prevent a privileged
host actor from replacing a path between checks, or prove which inode the
kernel ultimately mounted. Deployments must keep the approved workspace root
and its ancestors under trusted administrative control. Production acceptance
still requires Linux Docker integration tests, including rootless and
user-namespace configurations, and an explicit race test around container
creation. Do not treat these path checks as complete TOCTOU mitigation.
### Supervisor snapshot process-lifetime fencing

The Docker Engine supervisor requires a live container host PID and an explicit
zero RestartCount before it builds a runtime snapshot. It reads Linux
/proc/<pid>/stat field 22 before host evidence collection and again after the
second Docker inspect. The second inspect must retain the same immutable
container ID, host PID, restart count, image, labels, and resource limits.
Missing or non-zero restart counts, unavailable process identity, PID changes,
and process start-time changes fail closed. The resulting supervisor snapshot
carries the host PID, process start-time ticks, and restart count as mandatory
fields; the snapshot adapter rejects missing or restarted-container evidence.

This is a point-in-time process-lifetime consistency check, not cryptographic
attestation. It does not protect against a privileged host actor, a compromised
Docker daemon, or changes after evidence collection. Production deployment
still requires the trusted host observer, authenticated inventory source,
host preflight, and real Linux Docker/rootless/user-namespace integration tests.
### Required trusted evidence composition

The production gate-first Linux deployment factory accepts only a
LinuxHostRuntimeEvidenceBuilder whose boundary observer is a
LinuxHostBoundaryObserver and whose runtime inventory provider is an
AuthenticatedRuntimeInventoryProvider. An arbitrary callable evidence builder
is rejected before the Docker API client or executor is constructed. The
authenticated provider is intended to be composed with the fixed Unix-socket
host-agent probe, SO_PEERCRED UID check, HMAC envelope verification, freshness
validation, and durable nonce store. The operator remains responsible for
provisioning the agent socket, key material, service identities, nonce database,
and trusted host observer module through protected deployment configuration.

This structural check prevents accidentally wiring a task-controlled or
unauthenticated callable into the production factory; it does not prove the
host process, imported module, service unit, keys, or kernel are uncompromised.
Host preflight and independent deployment review remain mandatory.
### Host-agent key-file and service deployment hardening

The host-agent HMAC key loader validates every lexical parent directory as a
real directory, rejects symlinked or untrusted-owner components, and rejects
group/world-writable ancestors except root-owned sticky directories. It opens
the key with O_NOFOLLOW and verifies the opened descriptor's device/inode,
owner (when configured), regular-file type, private mode, bounded size, and
single-link property. This reduces pathname substitution and hard-link risks;
it does not protect against a compromised service UID, root, or kernel.

The example systemd unit is a deployment template, not an enabled service.
Install the environment file and key files through root-controlled provisioning,
keep the host-agent service UID separate from the Yuki client UID, and grant
the client only the socket group permission it needs. CAP_SYS_PTRACE is a
high-impact host capability required by the documented cross-UID procfs
observation path; deployments must validate the exact procfs/Yama behavior
and minimize the service's other privileges. Do not grant this capability to
the task container or general Yuki client process. The systemd template alone
does not prove a secure host installation.

### Atomic application-release record publication

The host publisher writes each signed execution record to a uniquely named,
private temporary file in the pinned store directory, fsyncs the file, and
publishes the completed inode with an atomic same-directory hard link that
fails if the immutable destination already exists. It then removes the
temporary name and fsyncs the directory. Readers open the final name relative
to the pinned directory descriptor and require a single-link regular file;
during the short link/unlink interval they fail closed rather than read a
record in a transitional state.

A process or machine crash after the final link but before temporary-name
removal can leave both names present. In that case the final record remains
complete but is rejected because its link count is greater than one. Recovery
must be performed by an operator after confirming that no publisher is active:
inspect the exact temporary/final pair, verify the final record's signature
and contents, remove only the orphan temporary name, and re-check that the
final file has one link. Do not automatically delete temporary files while
publishers may be running. This protocol prioritizes no partial reads and
no-overwrite semantics over automatic recovery.


### Host-agent shutdown signing fence

The managed host inventory service calls `agent.stop()` before closing its listener or
accepted client connection. The agent lifecycle lock fences the final clock read and
HMAC signing operation: if shutdown acquires the fence first, an in-flight collector
result is discarded and is not signed. A successful service start calls
`agent.resume()` before accepting requests. This protects restartable service objects
from signing results that complete after a shutdown transition.

This fence does not terminate a collector thread already running. The worker retains
its bounded slot until it exits, and the service process remains subject to the
systemd stop deadline. Hard cancellation still requires a separately supervised
collector process that does not inherit the signing key or other parent authority.

### Host inventory collector deadlines and capacity

The host inventory agent runs its trusted collector in a daemon worker with a
configured deadline (default five seconds) and a fixed concurrency limit
(default one; maximum eight). If the deadline expires, the IPC request fails
closed and no envelope is signed or returned. A late collector result is
discarded.

Python cannot safely terminate an arbitrary stuck thread. Therefore a timed-out
collector retains its concurrency slot until it actually exits. Further work
is rejected when all slots are occupied; the service does not create unbounded
threads or queue unbounded collector jobs. This bounds resource growth and
request latency, but does not provide hard cancellation of collector code.
Collectors must themselves use bounded subprocess, socket, and filesystem
operations. For collectors that may hang in native code or require enforceable
termination, deploy the collector in a separately supervised process with
OS-level resource and deadline controls; do not treat this thread deadline as
a process kill or security sandbox.

The example systemd unit uses `TimeoutStopSec=10`, which exceeds the
agent's default five-second collector deadline and allows the active request
handler to return after SIGTERM closes the listener. If operators raise the
collector deadline, they must raise the systemd stop timeout accordingly.
systemd's eventual SIGKILL remains the final process-tree cleanup boundary;
Python daemon collector threads are not independently cancellable. The
service must be restarted as a whole after forced termination, and the
authenticated provider's durable nonce store prevents previously consumed
responses from being replayed after restart.

On service shutdown, the Unix service now closes the currently accepted client
connection as well as its listener before unlinking its owned socket. This
interrupts IPC reads/writes and prevents a collector result from being
delivered to a client after shutdown begins. It does not forcibly stop the
collector thread; that work remains bounded by the collector deadline and
systemd's process-level stop policy.

The target architecture for stronger collector isolation is specified in
[host inventory collector process isolation](host-inventory-collector-isolation.md).
That document is a design contract, not an assertion that the separate worker
service is implemented or deployed. The current collector still runs in a
bounded daemon thread.


### Spawned host inventory collector boundary

`SpawnedRuntimeInventoryCollector` is an opt-in collector adapter for trusted,
spawn-picklable module-level callables. It uses Python's `spawn` start method so
the child starts in a fresh interpreter rather than inheriting the live parent
address space. The child receives only the collector and the five validated
execution identity strings; the host-agent HMAC key is not passed to it.
Results return over a one-way multiprocessing pipe as bounded canonical JSON,
not a pickle payload. The parent enforces a deadline, kills an overdue worker,
reaps it, rejects malformed/oversized results, and only then returns data to
the agent's parent-side schema validation and signing path.

This is process separation, not a complete OS security sandbox. The child runs
under the same OS identity and ambient filesystem/network permissions as the
host-agent service. The example systemd unit now applies aggregate
service-cgroup limits (CPUQuota=100%, MemoryMax=256M, MemorySwapMax=0,
TasksMax=32) and uses KillMode=control-group so systemd shutdown/termination
covers descendants that remain in that cgroup. These limits cover the agent
and all its workers together; they are not independent per-request quotas, and
they do not restrict syscalls or narrow filesystem access. The limits are
operator starting points and must be load-tested against the deployed collector
and host capacity before production rollout. Do not claim per-child CPU or
memory containment from these settings. For independent worker quotas or
untrusted collector code, use a separately managed transient systemd scope or
helper service with a dedicated UID, per-worker cgroup limits, seccomp/AppArmor
policy, and explicit process-tree supervision. Spawn requires a picklable
collector; closures and lambdas are not supported by this adapter. No HMAC
signing key or signer object may be included in the collector's serialized
state.

For the SBOM manifest leg, `SpawnableSBOMInventoryCollector` provides a
configuration-only, module-level callable. It carries the read-only manifest
directory, expected owner UID, byte and freshness limits, and the dedicated
SBOM publisher-verification key. The child reconstructs
`ReadOnlySBOMManifestStore` and `DigestBoundSBOMVerifier` locally for each
request. The SBOM publisher key is distinct from the host-agent IPC response
HMAC key; it is still present in the child process and is not protected from
same-UID inspection. Do not use the adapter as a privilege boundary. The
runtime-observer leg of the combined SBOM/live-inventory collector must also
be independently spawn-picklable before enabling the complete pipeline.

The current `LinuxHostBoundaryObserver` is not that runtime inventory leg:
it measures cgroup and workspace boundaries, but does not enumerate installed
packages or runtime versions. Likewise, `LinuxHostRuntimeEvidenceBuilder`
accepts Docker inspect data, an execution spec and a sandbox profile, whereas
the host-agent collector contract accepts only five bounded identity strings.
Do not adapt these interfaces by passing arbitrary Docker inspect dictionaries
through the IPC request or by executing commands inside the task container.

A production runtime observer needs a separately reviewed contract for
obtaining package/runtime evidence from a trusted host-side source, binding it
to the exact daemon-assigned container ID, host PID/process start time and
immutable image digest, and rechecking container identity after collection.
Image SBOM equality alone proves the published image inventory, not that the
running container filesystem has not changed. Until a concrete host-side
source and trust model are selected, the combined observer remains
intentionally unimplemented and the spawned adapter stays opt-in.
