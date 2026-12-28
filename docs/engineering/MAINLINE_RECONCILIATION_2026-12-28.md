# Yuki mainline reconciliation — 28 December 2026

## Scope and method

This is a source-level checkpoint against canonical `main` at commit
`e2cab07ca878c5a1e5bcfa6e54cb1b118cb05a27`. Files, selected historical PRs,
targeted branches, and the exact-head push workflow snapshot were inspected
through GitHub. This was not a local checkout or test execution. Branch search
was targeted, not an exhaustive inventory of every branch.

Do not interpret this document as a production-readiness certification.

## Canonical entry point

`main.py` remains a small lazy dispatcher for chat, standby/terminal, desktop,
web/API and CLI. Application composition belongs in the domain/runtime modules.
Do not turn `main.py` into a monolithic implementation file.

## Device pairing and heartbeat

The authenticated device HTTP API is already integrated on current `main`
through `api/runtime.py` and `api/inference.py` (`AuthenticatedInferenceAPI`).
It is not missing from `api/conversations.py`; reviewing that file alone led to
an incorrect earlier assessment.

Current routes include:
- owner-session `POST /v1/devices/pairing-challenges`;
- one-time-code `POST /v1/devices/pair`, returning the bearer token once;
- device-bearer `POST /v1/devices/heartbeat`;
- owner-session device listing, registry/history and revocation.

The API derives owner identity from the authenticated session, separates device
bearers from browser sessions, applies pairing/challenge rate limits, rejects
unexpected request fields, bounds request bodies, and omits token material from
device history. `AuthenticatedInferenceAPI._respond` applies
`Cache-Control: no-store` to JSON responses. The standard launcher binds to
loopback only and rejects public bind addresses; public deployment requires a
separately reviewed reverse proxy.

`tests/test_inference_api.py` contains coverage for one-time pairing, rate
limits, owner isolation, heartbeat replay rejection, device-vs-owner
authentication, revocation, and non-secret history. These tests were inspected,
not executed in this session.

Remaining acceptance: exact-head CI; ingress TLS; trusted reverse-proxy peer
configuration and monitoring/abuse alerting; and end-to-end deployment checks.
Inference job creation remains fail-closed with
`reservation_bound_admission_unavailable` until the owner-authorized
reservation/bind coordinator and crash-recovery acceptance suite are complete.

Historical device PRs #531–#533 and branches
`feature/device-agent-api`, `feature/device-agent-registry`, and
`fix/device-agent-runtime-composition-20261121` are based on older histories.
Current main has newer device pairing, agent, client and scheduler code. Do not
replace it with the older branch snapshots or merge them wholesale.

## Consent-aware learning

The core learning lifecycle is already present on main:
- `learning/consent.py`: separate local-learning and model-training consent,
  including a consent epoch;
- `learning/experience_store.py` and `learning/preference_store.py`: bounded,
  owner-scoped structured signals rather than conversation prompts/responses;
- `learning/service.py`: consent, insights, preferences, proposals and shared
  owner-erasure fencing;
- `api/learning.py`: authenticated consent, feedback, preference, insight and
  proposal routes;
- `automation/local_worker_runtime.py`: learning reconciliation worker and
  bounded supervisor, explicitly started by the host;
- `api/launcher.py` and `api/runtime.py`: application composition.

PR #1595 is based on an older integration branch and is not mergeable against
current main. The principal learning modules, API and worker composition it
describes are already present on main. Review any residual test/doc differences
selectively; do not merge or cherry-pick the stale branch wholesale.

Everyday adaptation is through explicitly consented memory, feedback,
retrieval and evaluated strategy preferences. It does not silently retrain or
rewrite foundation-model weights. Training eligibility metadata is not model
training.

## Memory lifecycle issue

A remaining race is documented in issue #339. In
`core/conversation_service.py`, the memory snapshot is retrieved and composed
before the later `context_guard()` is acquired. The guard prevents dispatch
when consent is currently disabled and serializes an in-flight turn against
revocation, but a disable/erase followed by re-enable between retrieval and
guard acquisition can make a pre-revocation snapshot appear authorized again.

`MemoryConsentStore` currently persists booleans without a generation/epoch.
The learning consent store demonstrates an epoch pattern, but memory needs its
own carefully designed snapshot-generation fence. Add a deterministic
retrieve -> revoke/erase -> re-enable -> resume regression test. Do not solve
this by holding a SQLite write transaction across model/network inference or
by nesting the current file locks; the latter risks cross-process lock
re-acquisition/deadlock. No patch was made in this session.

## Skills and self-improvement

Current main already contains the approved-skill runtime and skill-improvement
proposal/evidence/promotion-gate modules and authenticated proposal API. PR
#1592 therefore needs a file-level diff review, not wholesale restoration. Its
governance documentation should be compared and selectively recovered if it
adds requirements not already documented.

The old self-healing branch
`production/phase132-resilience-self-healing-primitives` contains a small
health monitor and approval-callback recovery registry. It is not production
self-healing: callbacks are arbitrary registered functions, approval is a
boolean callback rather than a one-time authenticated approval bound to an
immutable proposal digest/scope, and no timeout/rollback contract is enforced.
Do not wire it into autonomous mutation. Recovery proposals must remain
human-supervised, exact-scope and independently approved for testing and
deployment.

## Intelligence capability program

Main has model-independent intelligence status and benchmark catalog
foundations. The old `feature/yuki-intelligence-orchestrator` branch contains
a small owner-context-to-agent-loop wrapper, while
`feature/task-aware-model-routing` contains a task router. Both branches are
diverged from current main and require interface/security reconciliation before
any selective port. In particular, a boolean `allow_cloud` is not a substitute
for a trusted execution-bound cloud-consent grant.

The current `providers/factory.py` explicitly requires a trusted authorization
gateway, authenticated principal and policy revision for hybrid cloud routing.
The standard launcher must not silently bypass that boundary.

AGI/ASI are not achieved or verified product capabilities. Track memory
retrieval quality, reasoning/task success, planning reliability, tool-use
correctness, specialist coordination, calibration, creativity, latency/resource
use, robustness and human benefit as reproducible outcomes. Benchmark scores
must never grant permissions. Python remains the orchestration baseline;
Rust, C++, CUDA, Triton, JAX, Mojo/MAX and TypeScript should be added only for
measured workloads with reproducible benchmarks and tested fallbacks.

## Selected branch comparison snapshot

GitHub compare results against current main:

| Branch | Ahead | Behind | Disposition |
|---|---:|---:|---|
| `feature/device-agent-api` | 9 | 2,977 | Older device stack; do not wholesale merge |
| `feature/device-agent-registry` | 5 | 2,977 | Older registry foundation; main is newer |
| `fix/device-agent-runtime-composition-20261121` | 41 | 2,264 | Older composition; compare individual tests only |
| `feature/agent-learning-orchestrator` | 94 | 2,977 | Broad stale branch; selective audit only |
| `feature/specialist-outcome-learning-integration` | 191 | 2,977 | Broad stale branch; selective audit only |
| `feature/yuki-intelligence-orchestrator` | 2 | 2,977 | Small candidate; interface reconciliation required |
| `feature/task-aware-model-routing` | 2 | 2,977 | Cloud-consent boundary must be reconciled |
| `feature/native-intelligence-assessment-v1` | 1,310 | 2,157 | Very broad divergence; no wholesale merge |
| `production/phase108-device-pairing` | 20 | 3,132 | Older device/memory-conflict branch |
| `production/phase132-resilience-self-healing-primitives` | 16 | 3,130 | Approval semantics insufficient for autonomous mutation |

These comparisons are targeted examples, not a complete branch audit. No branch
was rewritten or deleted.

## CI and release status

The exact-head push workflow snapshot for
`e2cab07ca878c5a1e5bcfa6e54cb1b118cb05a27` contained 17 runs: 14 queued and 3
pending, with no completed result. Tests were not executed locally in this
connector-only session. Do not claim a passing test suite.

`core/production_release_gate.py` currently reports requirements as
unverified and `production_ready=false`; the release gate is an inventory, not
an evidence collector. `docs/RELEASE_READINESS.md` continues to describe Yuki
as a restricted developer preview, with significant packaging, provider,
inference-admission, memory/learning and operations work outstanding.

## Changes made during this checkpoint

- Updated existing issue #566 with the corrected device API implementation
  evidence and remaining deployment/CI acceptance criteria.
- Updated PR #1595 with the mainline learning reconciliation.
- No source implementation was changed; no tests are claimed as run.
- No PR was created, merged, closed, retargeted or deleted. No branch was
  rewritten or deleted.
