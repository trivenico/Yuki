# Yuki engineering checkpoint — 22 December 2026

## Repository state

- Canonical repository: `trivenico/Yuki`
- Default branch: `main`
- Main HEAD observed during this checkpoint: `2d772a031aab2f48405d97afb437228a62ea9aa7`
- `main.py` remains the lightweight, lazy-loading dispatcher for desktop, web/API, CLI, and integrated-terminal surfaces. Domain composition belongs in runtime modules; do not eagerly import every subsystem from the entrypoint.
- No PR was created, merged, or closed; no branch was deleted.

## Exact-head CI observation

The push-event workflow query for the observed main HEAD returned 17 runs:
- 7 completed successfully;
- 9 in progress;
- 1 pending (`Yuki quality gates`).

This is not a green CI result. The in-progress runs and pending quality gate must complete successfully before the commit can be called CI-verified. No local test suite, clean-install test, or production acceptance run was performed in this GitHub-only checkpoint.

## Critical inference reliability blocker — issue #562

The current `automation/local_inference_worker.py` runs provider operations synchronously on the worker thread and starts a daemon thread only for lease heartbeats. It checks the monotonic deadline after the provider operation returns. The current `providers/ollama.py` uses synchronous urllib reads with socket-operation/inactivity timeouts. A provider that blocks indefinitely, or continuously trickles bytes, can keep `run_once()` blocked beyond the intended wall-clock deadline.

The worker does suppress late results after lease loss/deadline detection, but that is not bounded cancellation. Do not close #562 or claim it solved until a genuinely cancellable transport or bounded isolated process boundary is implemented and tested for:
- permanently blocked providers;
- continuously trickling responses;
- bounded process termination and cleanup on supported operating systems;
- bounded IPC, response size, concurrency, and resource use;
- cancellation and lease-loss races with no late commit;
- no automatic replay when provider completion is uncertain.

Do not use unsafe thread termination or unbounded helper threads as a substitute.

## Selective legacy capability recovery

### PR #1513 — execution specifications and operational awareness

The current draft adds three modules (`automation/agent_execution_spec.py`, `core/awareness.py`, `core/proactive_awareness.py`) but has no tests or runtime integration. The spec's budget fields are descriptive, not enforced execution grants. Awareness is application state, not consciousness, and must remain read-only untrusted context—not policy, permission, identity, or consent. A review comment requests malformed/oversized input, graph-cycle/missing-dependency, finite JSON, provenance, and bounded-awareness tests before recovery.

### PR #1514 — private SQLite parent directories

The current draft changes permissions on an existing caller-supplied parent directory with unconditional `chmod(0700)`. This can break shared workspaces and unrelated applications. Prefer a dedicated Yuki-owned private directory or fail closed when a supplied parent is not already private. A review comment requests ownership, symlink/race, sidecar, and cross-platform tests. No merge was performed.

### PR #1473 — task-contract-bound specialist approvals

This small draft adds SHA-256 task-contract fingerprints to approval actions in the existing `core/agent_orchestration.py` path. The same behavior is already present on main: the current mainline file computes a canonical fingerprint from agent, task ID, description, requested capabilities, dependencies, and approval flag; the tests and documentation also cover privacy-preserving approval reasons. This PR appears superseded by mainline and should be rechecked before any further action; do not merge duplicate code.

### Broader open review tracks

The refreshed open-PR inventory includes:
- #1498 shared Brain/conversation runtime composition;
- #1512/#1519 persistent skill-review enforcement;
- #1513 bounded execution specs and operational awareness;
- #1593 evidence-based intelligence assessment/ASI research catalog;
- #1595 consent-gated preference learning;
- #1598–#1606 account erasure, owner memory, OAuth, and conversation deletion;
- #1610/#1611 request-bound classified cloud consent and runtime wiring;
- #1088 reservation/job lifecycle integration;
- #1492 100 specialist profiles;
- #1577–#1583 Brain/worker/desktop runtime composition;
- #1591 production release evidence gate.

These are independent, mostly draft review tracks with divergent base branches. They are not capabilities of main merely because they exist as PRs. Reconcile against current main contracts and selectively port only unique, tested work. Avoid wholesale merges and duplicate sources of truth. No PR was created, merged, or closed in this checkpoint.

## Open operational issues

The refreshed open issue list includes #562 (hard inference deadlines), #558 (specialist lease renewal), #561 (claim fencing), #560 (no automatic replay), #568/#576 (capacity reservations and job binding), #575 (idempotent reservation retries), and #331 (rootless Podman acceptance). Keep each open until its own acceptance evidence is present. In particular, do not enable reservation-backed inference until the encrypted operation journal, exact shared service wiring, dual lease renewal, crash reconciliation, and no-replay race tests are complete.

## Intelligence and implementation policy

Yuki can improve from everyday conversations and tasks through explicit owner-controlled memory, retrieval, feedback, preference learning, evaluation, and versioned knowledge. This does not require silently retraining foundation-model weights, and it must honor consent, deletion, retention, and provenance.

AGI/ASI remain research ambitions, not demonstrated product capabilities. Measure progress using task success, calibration, memory retrieval and deletion correctness, latency, resource use, robustness, oversight, and human benefit. Python remains the authorization/orchestration source of truth; TypeScript is for UI. Add Rust, C++, CUDA, Triton, JAX, or Mojo/MAX only when representative benchmarks justify the extra operational burden and tested fallbacks preserve parity.

## Production release gate

Do not call Yuki production-ready until exact-main CI is green, clean installation and upgrade are verified, supported-platform tests pass, authorization and owner-isolation tests pass, migrations and backup/restore/erasure drills are proven, observability and rollback are documented, and operational acceptance is signed off.
