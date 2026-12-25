# Specialist worker process boundary — design decision

**Status:** required design before a production process adapter  
**Date:** 25 December 2026  
**Applies to:** `automation/worker_process_manager.py`, `automation/specialist_worker_deployment.py`, specialist task execution

## Decision

Do not implement a production adapter by passing the current worker callback to Python's `multiprocessing` spawn context. The manager currently creates a nested `run_worker` closure over a live `WorkerSupervisor`, runtime, worker, handlers, activation registry, and health store. That is not a stable, serializable spawn contract. Replacing a test thread with a spawn process without redesign would either fail to pickle the closure/dependency graph or encourage unsafe serialization of live authority-bearing objects.

The production boundary must be a versioned, validated bootstrap protocol. A child must reconstruct only the minimum trusted runtime it needs from packaged code and validated non-secret configuration. It must not receive a database connection, database path with unrestricted write authority, device credential, owner-erasure authority, worker claim token, lease token, or arbitrary executable/import path from a manifest.

## Required architecture

1. **Parent-owned control plane.** The host process owns durable task state, claims, lease tokens, activation/manifest authority, owner identity, erasure fencing, and the authoritative audit trail.
2. **Narrow IPC broker.** The child requests bounded operations from a parent broker. The broker authenticates the child process instance and revalidates worker identity, active manifest digest, exact activation generation, task ownership, and operation-specific policy on every request. The child never receives the underlying database handle or reusable lease authority.
3. **Versioned bootstrap descriptor.** The descriptor contains only a protocol version, opaque deployment/worker identifiers, bounded worker limits, and allow-listed handler identifiers. Validate exact keys, types, lengths, numeric bounds, and compatibility before process creation. Reject unknown fields and arbitrary import paths.
4. **Trusted child reconstruction.** The child resolves handler identifiers against code packaged with Yuki and constructs local provider/runtime clients from host-approved configuration. Secrets are obtained through a separately scoped secret-delivery mechanism; they are never copied wholesale from the parent environment or serialized in the descriptor.
5. **Activation fencing.** The parent broker checks the exact active activation generation and manifest digest immediately before each task/handler authorization. Launch-time checks are not sufficient. Deactivation/revocation must invalidate outstanding child requests.
6. **Readiness handshake.** The child sends a protocol-versioned ready message only after bootstrap validation, broker authentication, and health initialization. Parent readiness is not inferred from process liveness. Startup has a monotonic deadline and bounded cleanup.
7. **Bounded lifecycle.** Apply OS-level CPU, memory, process-count, file-descriptor/handle, and wall-clock limits where supported. Use a sanitized environment, explicit working directory, restricted filesystem/network policy, bounded framed IPC messages, and terminate/kill escalation after a documented grace period.
8. **No uncertain replay.** A child crash or lost IPC response must not cause automatic task replay. Parent-side durable claim/lease state and idempotency rules determine whether work can safely resume; ambiguous outcomes remain fenced for reconciliation.
9. **Observable shutdown and crash handling.** Record bounded, redacted exit reason/exit code and startup stage. Health status distinguishes starting, ready, stopping, crashed, and unknown. Telemetry failure must not grant authority or block containment.

## Current incompatibilities and blockers

- `WorkerProcessManager.start()` currently accepts a Python callable and creates a nested closure around the live supervisor. This must be replaced or wrapped by a top-level bootstrap entrypoint plus a serializable descriptor before using spawn.
- `SpecialistTaskWorker` currently depends on a `TaskRuntime` that directly owns task operations. A production child must not inherit this database/lease authority; the task operations need a parent-side broker interface or an equivalent independently authenticated service boundary.
- The current host handler map contains Python callables. Production bootstrap should resolve stable, allow-listed handler IDs inside the child rather than pickle arbitrary callables.
- Current readiness is an event callback in the same process abstraction. A production adapter needs an authenticated, framed child-to-parent readiness message tied to the exact child instance.
- No production OS resource policy, sanitized child environment, scoped secret-delivery contract, real spawn integration test, crash recovery, or cross-platform containment acceptance is currently established.

## Acceptance gates

- Spawn-based integration tests on supported Linux, macOS, and Windows runners.
- Tests proving no database/lease/credential authority is present in child bootstrap state or environment.
- IPC authentication, replay, message-size, schema, timeout, child-death, parent-death, and broker-disconnection fault-injection tests.
- Activation change/deactivation races tested at the broker boundary.
- OS resource-limit and filesystem/network policy tests where the platform supports them; explicit documented fallback behavior elsewhere.
- Graceful shutdown, forced termination, orphan detection, and ambiguous-task outcome tests.
- Full exact-head CI, clean-install verification, and security review before any standard launcher or hosted deployment enables this worker.

## Operational policy

This remains an explicitly host-configured capability. Construction/import must not start workers. Do not enable it in the standard web launcher, desktop startup, or CLI by default. Do not merge the historical fork-based adapter wholesale: a forked live application process is not a substitute for the parent-owned authority and broker boundary above.

Python remains the orchestration layer. Rust/C++/CUDA/Triton/JAX/Mojo should be introduced only for measured hot paths and must not weaken this process/authority boundary.
