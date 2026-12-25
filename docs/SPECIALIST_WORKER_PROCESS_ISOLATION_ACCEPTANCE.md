# Specialist worker process isolation acceptance

**Status: not production-ready.** The current specialist process manager is a host-injected lifecycle abstraction. It is not itself an OS sandbox and does not provide a spawn-safe child protocol.

## Current implementation boundary

- `automation/worker_process_manager.py` constructs a nested `run_worker` closure over a live `WorkerSupervisor`, runtime, handlers and authorization dependencies, then passes that callable to the injected adapter.
- `automation/specialist_worker_deployment.py` composes those live objects in the host process. Construction is side-effect free, but the resulting deployment is not serializable as a child launch request.
- `tests/test_worker_process_manager.py` uses in-process/thread-backed fakes for lifecycle and readiness behavior. Those tests verify manager logic, not OS process isolation.
- `providers/isolated_ollama.py` uses a separate spawned process for a bounded local provider operation. That process boundary is not a specialist worker runtime and does not establish worker fleet isolation.

## Legacy adapter audit

The historical `feat/posix-multiprocessing-worker-adapter` branch uses the `fork` start method because the composed worker contains host callables and runtime objects that are not pickleable under `spawn`. It refuses to fork unless called from the main thread with exactly one active thread. Its adapter test uses a lambda target.

That implementation is not suitable as a production default for threaded web or desktop hosts: forking a multithreaded application can inherit locks and inconsistent client state. It is not a spawn-safe reconstruction protocol. Do not merge the branch or cherry-pick its adapter wholesale.

Other historical worker branches are substantially divergent and combine worker changes with broad unrelated runtime, API, authorization and storage changes. Review individual contracts against current main rather than merging those branches.

## Required spawn-safe architecture

### 1. Parent-owned launch descriptor

Define a versioned, strict, bounded JSON descriptor containing only non-secret identifiers and immutable execution pins, for example:

- protocol version and unique deployment/child instance ID;
- validated worker ID;
- trusted runtime-profile identifier resolved from host configuration;
- specialist IDs and exact approved manifest version/digest pins;
- bounded resource-policy profile identifier;
- bounded startup deadline and protocol feature version.

Reject unknown fields, duplicate IDs, invalid digests, oversized payloads and unsupported protocol versions. Never put arbitrary import paths, Python callables, shell commands, environment assignments, database handles/paths, API keys, browser cookies, device credentials, worker claim tokens or lease tokens in the descriptor.

### 2. Trusted child reconstruction

Use a module-level importable bootstrap target compatible with Python multiprocessing `spawn`. The child resolves the runtime profile and handler registry from a fixed host-owned allowlist. It must not dynamically import a manifest-supplied module or execute manifest content. If a required dependency cannot be reconstructed safely in the child, startup must fail closed rather than falling back to `fork` or threads.

### 3. Parent remains the authority

The parent retains task creation, owner identity, authorization, claim/lease issuance, activation state, manifest pins, cancellation, revocation and owner-erasure fences. The child receives no direct database authority or reusable worker claim credential. Every task operation goes through a narrow parent broker that rechecks the current claim, owner, activation generation, manifest digest and cancellation/erasure state.

### 4. Authenticated readiness and IPC

Use bounded, framed messages with strict schemas and monotonic deadlines. Authenticate the exact child instance; a generic shared event is not sufficient proof of identity. Readiness must bind to the expected deployment ID, protocol version and activation pins. Reject stale, replayed, oversized, malformed or out-of-order messages. Parent authorization is repeated for each operation, not just at startup.

### 5. OS and fleet resource controls

Apply enforceable per-child CPU, memory/RSS, process-count and wall-clock limits using supported platform mechanisms. Sanitize the environment; scope filesystem and network access; avoid inheriting unrelated file descriptors and secrets. Add host-wide fleet admission so concurrent children cannot exceed configured capacity. A timeout alone is not a memory or network sandbox.

### 6. Shutdown and failure semantics

Parent owns cooperative cancellation and bounded shutdown. Escalate to terminate/kill only after the configured grace period and record the outcome. Child crash, parent crash, IPC ambiguity, claim expiry, owner cancellation or device revocation must never trigger automatic replay of uncertain work. Any retry is a new explicitly authorized task with lineage.

## Required acceptance evidence

- Real `spawn` integration tests on supported Linux, Windows and macOS runners; no thread fake is counted as process isolation.
- Child startup from the module-level bootstrap with only the validated descriptor and explicitly provisioned IPC channels.
- Authenticated readiness, malformed/replayed IPC rejection and per-operation parent authorization tests.
- Tests for process-start failure, early child exit, timeout, memory/CPU/process limits, cancellation, lease loss, owner erasure, device revocation, parent shutdown and terminate-to-kill escalation.
- Fleet admission tests under concurrent launches and repeated startup/shutdown.
- Evidence that no task result is committed after a lost claim or cancellation fence.
- Exact-commit CI matrix completed successfully before enabling the adapter in production.

Until all of these requirements are implemented and verified, keep specialist process startup host-injected and disabled unless a deployment explicitly supplies a reviewed adapter. Do not describe the current manager or local Ollama subprocess as complete specialist worker sandboxing.


## Exact-child IPC identity pin — 25 December 2026

Mainline `automation/worker_ipc_protocol.py` now supports optional exact `expected_worker_id` + `expected_instance_id` pinning on an authenticator. A partially supplied identity is rejected; a message for another worker or child instance is rejected before replay state is advanced. Multi-child receivers remain supported, but their host must authorize each returned identity. Added focused tests in `tests/test_worker_ipc_protocol.py` for mismatched worker IDs, mismatched instance IDs and incomplete pin configuration.

Commit: `0c9b7b39228b0e6927c81e85b1e1494bba207b2d`. This strengthens the IPC primitive only: the process manager does not yet instantiate or wire this authenticator into a transport, and there is still no spawn-safe child bootstrap, per-operation authorization broker, OS resource enforcement or fleet admission. Tests were not executed locally; exact-head Actions must be checked before treating them as verified.


## Historical worker branch delta check — 25 December 2026

Compared these worker-related branches to the current main parent `ea31be7c1444ef34ee1033a4c75d47ede6760b74`:

- `fix/specialist-worker-cancellation-handling`: 2 commits ahead / 2,555 behind, limited to `automation/specialist_worker.py` and its tests. Main already contains the cancellation race handling plus stronger heartbeat-loss, shutdown-event, and final compare-and-swap checks; the old branch is superseded and should not be merged.
- `feat/approval-broker-worker-integration`: 115 ahead / 2,470 behind with a broad multi-domain diff. It contains potentially useful historical broker/evaluation/memory code, but cannot be merged wholesale; reconcile individual contracts against current task approvals, capability gateway and owner authorization.
- `feat/specialist-worker-readiness-handshake`: 368 ahead / 1,716 behind with a broad API, workflow, scheduler and worker diff. It does not constitute a safe isolated readiness implementation; the current mainline still requires the exact-child authenticated protocol to be wired into a spawn bootstrap.
- `feat/worker-runtime-firewall-binding`: 913 ahead / 2,396 behind with a very broad runtime, OAuth, tool, network and API diff. It is reference-only until each firewall and tool-policy change is independently reviewed against current request-bound authorization.

No branch was merged, changed or deleted. These comparisons reinforce the file-by-file recovery approach rather than branch merges.
