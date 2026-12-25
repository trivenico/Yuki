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

## Incremental launch-descriptor foundation — 25 December 2026

Added `automation/worker_launch_descriptor.py` and focused tests in `tests/test_worker_launch_descriptor.py`.

- Defines a frozen, versioned descriptor with validated worker/instance IDs, trusted runtime/resource profile IDs, bounded specialist IDs, exact SHA-256 manifest pins and a bounded startup deadline.
- Uses canonical bounded JSON; rejects duplicate JSON keys, unknown fields, unsupported versions, malformed identities, duplicate specialists, mismatched manifest pins, invalid digests, non-finite JSON constants, oversized payloads and integer tokens that exceed Python JSON conversion limits.
- The descriptor deliberately excludes arbitrary module/import paths, Python callables, shell commands, environment assignments, database handles/paths, credentials, task payloads and worker claim/lease tokens.
- Exposes a deterministic SHA-256 digest suitable for binding a future authenticated readiness handshake.
- This is a data-contract primitive only. It is not yet consumed by a spawn target or process manager; it does not reconstruct runtime dependencies, provide IPC transport/authorization, apply OS resource limits or establish process isolation. Production worker startup remains fail-closed.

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


## Mainline and legacy-PR recheck — 25 December 2026 (`88e932cbb9237cd10bbc6f66d9bd627cebd53cec`)

- Rechecked the canonical `main` ref and the current worker implementation at this exact head.
- The latest launch-descriptor parser hardening converts oversized JSON integer-token conversion failures into the documented `WorkerLaunchDescriptorError("descriptor_json_invalid")`; it does not change the process-manager integration boundary.
- Draft PRs #1444, #1445 and #1536 remain reference material for the host-injected lifecycle manager and composition. Their own descriptions explicitly leave the real process adapter, OS isolation, resource limits and production startup wiring to the deployment host. The current mainline has since added readiness checks and lock-boundary hardening, but still passes a nested closure over live supervisor/runtime objects to the adapter.
- `WorkerIPCAuthenticator` provides bounded authenticated envelopes, direction binding, sequence replay rejection and optional exact worker/instance pinning. It is not yet connected to a child transport, readiness handshake or parent authorization broker.
- The historical POSIX adapter is not an acceptable shortcut: its `fork`-based assumptions and live callable target do not establish safe `spawn` reconstruction for threaded web/desktop hosts. Broad historical branches remain unsuitable for wholesale merge.
- The exact-head push query returned 17 Actions runs (16 queued and 1 pending at this check); no completed result was available. The combined commit status had no status entries. No test pass is claimed.
- No source-level spawn bootstrap was added in this pass: the repository does not yet expose a trusted, reconstructable child runtime profile and parent-owned task-operation broker. Adding a module-level target without those pieces would create a misleading no-op or leak live authority into the child.
- Keep the worker deployment fail-closed. Next implementation must introduce the allowlisted child runtime reconstruction and narrow parent broker together, then wire the existing descriptor and IPC authenticator into a real `multiprocessing.get_context("spawn")` integration test matrix. Preserve no-uncertain-replay, owner erasure, activation and lease-fencing invariants.


## Current-main re-audit — 25 December 2026 (main `95332cba8c1ddf0a1d48505922999c843ef87329`)

### Source-level findings

- `automation/worker_launch_descriptor.py` now provides a strict immutable, bounded descriptor and deterministic digest. It is not consumed by the current process manager.
- `automation/worker_process_manager.py` still creates a nested `run_worker` closure over a live `WorkerSupervisor` and passes it to the injected adapter. Its fake/thread-backed tests establish lifecycle behavior, not spawn compatibility.
- `automation/worker_ipc_protocol.py` provides authenticated bounded envelopes, direction separation, replay sequencing and optional worker/instance identity pins. No production transport, readiness handshake, key provisioning or per-operation authorization broker consumes it yet.
- `automation/specialist_worker_deployment.py` still composes live host-side runtime objects; no trusted child-side reconstruction registry or resource-profile enforcement backend was found in the reviewed path.
- The existing `providers/isolated_ollama.py` child is a bounded provider-operation subprocess, not the specialist runtime. Do not conflate these two process boundaries.

### Historical branches and PR status

Compared the following branches against this exact main: `feat/posix-multiprocessing-worker-adapter` (385 ahead / 1,741 behind; 102 changed files), `feat/posix-worker-host-bootstrap` (387 / 1,741; 102 files), `feat/host-worker-process-manager` (356 / 1,741; 97 files), `feat/worker-process-startup-verification` (364 / 1,741; 99 files), `feat/specialist-worker-readiness-handshake` (368 / 1,741; 99 files), and `test/wi-6u13g-multiprocess-worker-reliability` (613 / 1,757; 179 files). All are heavily divergent; none is a safe wholesale merge or cherry-pick base. The POSIX adapter's fork/live-callable approach remains unsuitable for threaded web/desktop hosts. Recover only isolated contracts after independent validation.

PRs #1546 (fleet reports/audit), #1547 (authenticated fleet operations API), #1444 (host-injected manager), #1445 (deployment composition), and #1536 (manager integration) were re-read and remain open drafts. Their corresponding bounded capabilities have already been selectively represented on main as described in earlier sections of this document. No PR state or branch was changed.

### Tracking issue hygiene

Issue #562's current GitHub title is `fix(inference): enforce wall-clock deadlines and renew local worker leases`, while its body contains extensive specialist-worker process-isolation acceptance history. Do not infer scope from its number/title alone. The worker-isolation acceptance in this document remains the source-of-truth technical checklist; reconcile the issue title/body separately rather than silently treating unrelated inference and specialist-worker work as one acceptance gate.

### Decision and remaining blockers

No spawn bootstrap was added in this pass. A module-level target alone would not be secure or useful without an allowlisted child runtime reconstruction contract, parent-owned task broker, authenticated channel/key lifecycle and enforceable resource backend. The next implementation must compose those pieces together and prove them with real `multiprocessing.get_context("spawn")` tests on Linux, Windows and macOS. Add per-child CPU/memory/process limits and fleet admission, and prove that claim loss, cancellation, owner erasure and revocation prevent late result commits. Keep production specialist worker startup disabled/fail-closed until exact-head CI passes the complete matrix.

Verification: source and PR/branch metadata were fetched from canonical main/current GitHub state. No local test run occurred in this review. No test pass or production isolation claim is made.
