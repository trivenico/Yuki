# Specialist worker process production gate

**Status: blocked — do not enable unrestricted specialist process execution.**

This document records the acceptance boundary for moving Yuki's specialist workers from the current host-injected lifecycle abstraction to a real, cross-platform process runtime.

## Verified current boundary

- `automation/worker_process_manager.py` accepts a host adapter and currently constructs a nested `run_worker` closure that captures the live supervisor and readiness event. That target is not a portable `multiprocessing` spawn entry point.
- `automation/worker_launch_descriptor.py` provides a bounded, strict, non-secret data descriptor. It is not an executable bootstrap or an authorization grant.
- `automation/worker_ipc_protocol.py` provides authenticated, bounded JSON envelopes and replay rejection. It explicitly does not provide confidentiality, key exchange, OS isolation, transport security, or operation authorization.
- Unit tests using fake adapters establish manager state behavior, not process isolation or cross-platform spawn correctness.

## Required architecture

1. Keep process creation behind a trusted host-owned adapter. The child entry point must be a module-level importable function with a versioned, bounded, data-only argument contract. Never pass a closure, bound live supervisor, database connection, provider instance, callable, or secret in the spawn payload.
2. Reconstruct only an allowlisted runtime profile in the child. Resolve specialist IDs to reviewed, digest-pinned host handlers; do not import executable paths or commands from user-controlled manifests.
3. Keep task ownership, authorization, durable state transitions, leases, reservation authority, and result publication in the parent. The child requests operations over a narrowly scoped broker; the parent rechecks owner, task, claim generation, activation generation, policy revision, and cancellation state on every request.
4. Use authenticated, direction-separated IPC with per-child identity pins, monotonic sequence/replay checks, strict schemas, bounded payloads, deadlines, and explicit error handling. Provision keys through a protected host channel. Do not mistake message authentication for encryption or authorization.
5. Make startup a state machine: create child, authenticate peer, verify descriptor digest and runtime identity, receive readiness, then admit work. On timeout or partial startup, revoke the instance and reap it before releasing identity or capacity.
6. Enforce OS-level least privilege and resource ceilings: dedicated working directory, sanitized environment, no inherited credentials, restricted filesystem/network access, CPU/memory/process limits, and platform-specific hard termination after a bounded cooperative grace period.
7. Fence late results after cancellation, lease expiry, worker restart, activation revocation, or reservation-generation change. Uncertain side effects must be reconciled against authoritative state; never blindly replay them.
8. Provide deterministic shutdown and crash recovery. The parent must retain enough durable lifecycle evidence to distinguish stopped, exited, startup-failed, and unknown children without treating a heartbeat as proof of task completion.

## Release acceptance

- Real `multiprocessing` spawn tests using only module-level bootstrap functions; run on supported Windows and Linux CI.
- Tests for child import failure, malformed descriptor, wrong digest, forged/replayed IPC, peer mismatch, readiness timeout, parent death, child crash, cancellation races, late result fencing, activation revocation, lease expiry, and resource exhaustion.
- Verify no database handle, API token, provider credential, task payload, or authority-bearing object crosses the process boundary.
- Demonstrate OS resource limits and process reaping on each supported platform; fake adapters are not evidence.
- Run focused tests, full repository tests, security tests, and exact-commit CI before enabling the runtime.
- Keep production execution disabled until every required gate passes and the host adapter is wired into controlled application startup/shutdown.

## Implementation sequence

1. Replace the closure-based target with a module-level bootstrap and a serializable launch descriptor.
2. Implement and test the trusted host adapter for Windows and Linux spawn semantics.
3. Add parent-owned operation brokering and generation-fenced result publication.
4. Add OS sandbox/resource controls and crash-safe lifecycle reconciliation.
5. Integrate through the existing runtime composition layer; keep `main.py` a small lazy dispatcher.
6. Enable only the reviewed, explicitly configured worker profiles after CI and security acceptance.

This is an engineering gate, not a claim that the listed capabilities already exist.