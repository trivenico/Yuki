# Yuki intelligence capability roadmap

**Status date:** 25 December 2026  
**Scope:** engineering roadmap, not a claim that Yuki currently has AGI or ASI.

Yuki should become a dependable personal assistant by improving measurable capabilities in a controlled, evidence-based way. Human-level general intelligence and superintelligence remain research goals; they cannot be delivered by adding a persona prompt, a catalog of agents, or an unvalidated self-learning loop.

## Product and runtime principles

- Keep one logical Yuki identity and one canonical application/service layer. The lightweight `main.py` remains the stable entry point; it dispatches into `yuki_cli.py`, API, desktop and specialist runtimes rather than becoming a monolithic implementation.
- Keep model providers replaceable. Memory, planning, skills, approvals, audit and evaluation must not depend on one model vendor.
- Treat specialist profiles as capability definitions. A catalog of 100 profiles is not 100 live autonomous processes. Execution requires an approved manifest, a trusted handler, least-privilege capabilities, bounded resources, supervision and an audit trail.
- Learn first through explicit feedback, reviewed examples, retrieval, reusable skills and evaluated policy/configuration changes. Do not silently train production model weights from private conversations.
- Separate cloud-safe work from local/device-only work. Never upload local-only content or silently reroute work that requires a named device.
- Keep self-modification, permission changes, deployment and external side effects behind explicit owner approval and rollbackable release processes.

## Capability workstreams and acceptance evidence

| Workstream | Intended capability | Engineering implementation | Evidence required before claiming maturity |
|---|---|---|---|
| Transferable skills | Reuse a learned procedure in a different domain | Versioned skill contracts, typed inputs/outputs, preconditions, examples, provenance and tool-capability declarations | Held-out cross-domain tasks; no leakage from evaluation examples; regression suite |
| Reasoning and planning | Break novel goals into verifiable steps | Explicit plan/act/observe/revise loop, uncertainty tracking, constraints, checkpoints and bounded retries | Multi-step task success, recovery rate, calibration and cost/latency benchmarks |
| Long-term memory | Retain useful context without uncontrolled accumulation | Owner-scoped memory, source provenance, confidence, expiry, consent, correction and deletion lifecycle | Cross-owner isolation, consent/revocation tests, deletion/backup verification, retrieval precision |
| Learning from feedback | Improve preferences and workflow selection | Explicit ratings/corrections, consent-gated preference records, offline evaluation and reviewed promotion | Before/after benchmark with held-out tasks; opt-out and deletion tests |
| Decision support | Compare options and explain trade-offs | Evidence ledger, assumptions, alternatives, uncertainty and decision records | Calibration, factuality, reproducibility and human review |
| Research and creativity | Explore alternatives and synthesize evidence | Source-aware research, hypothesis generation, critique and citation checks | Source quality, citation entailment, novelty review and reproducibility |
| Intelligence amplification | Help the owner think and work more effectively | Research briefs, structured plans, drafting, analysis, workflow automation and knowledge capture | Time saved, task quality and user acceptance measured against baseline |
| Specialist workforce | Delegate bounded subproblems | Approved specialist manifests, least-privilege tools, isolated workers, budgets, heartbeat and supervisor | Activation, isolation, audit, shutdown, recovery and no-duplicate-execution tests |
| Performance | Faster response and better throughput | Async I/O, bounded concurrency, caching with invalidation, model routing and profiling | p50/p95 latency, throughput, memory/CPU and cost under representative load |
| Safety and privacy | Prevent unauthorized access or side effects | Capability grants, explicit approvals, owner/device fences, secret isolation, retention and audit | Threat-model review, adversarial tests, backup/restore and incident exercises |

## Learning without task-specific model training

The initial target is **compositional generalization**, not a promise that Yuki can solve every unseen task.

1. Convert successful, owner-approved workflows into versioned skills with explicit inputs, outputs, preconditions, failure modes and required capabilities.
2. Retrieve candidate skills by semantic and symbolic relevance; verify their preconditions before use.
3. Compose skills into a plan, checking that each step's output satisfies the next step's input contract.
4. Use a bounded execution loop with budgets, deadlines, cancellation and checkpoints.
5. Evaluate the result against the original goal and observable acceptance criteria.
6. Capture explicit user feedback only when consent permits; create a candidate improvement record.
7. Run offline regression and cross-domain evaluations. Promote a skill or policy change only after review and a reversible release.

This can reduce the need for per-task model fine-tuning, but it does not eliminate the need for capable base models, good data, domain tools, evaluations or human oversight.

## Memory architecture requirements

Memory should be separated into:
- **Working context:** short-lived state for the active task.
- **Episodic records:** owner-scoped summaries of past interactions and outcomes, with provenance and expiry.
- **Semantic knowledge:** reviewed facts and documents with source attribution and freshness.
- **Procedural memory:** versioned skills and workflows.
- **Preference memory:** explicit, consent-gated user preferences with correction and deletion support.

Every memory record needs an owner boundary, source, creation/update time, confidence or review status, retention policy and deletion path. Retrieval must not turn untrusted documents into instructions. Account deletion must propagate through derived indexes, exports, encryption keys and backups before it can be called complete.

## Compute and continual learning

The hybrid language/runtime boundaries, optional GPU/native acceleration policy, and safe everyday-learning pipeline are specified in [COMPUTE_AND_LEARNING_ARCHITECTURE.md](COMPUTE_AND_LEARNING_ARCHITECTURE.md). Python remains the required control plane; Rust, C++, CUDA, Triton, JAX, Mojo/MAX and TypeScript are optional components selected by measured need. Daily adaptation uses consent-aware memory, preferences and reviewed skills; it does not imply automatic model-weight training.

## Mathematical foundations

Linear algebra, probability and optimization are planned as measurable engineering foundations—not as a shortcut to AGI/ASI. The detailed implementation and evaluation plan is in [MATHEMATICAL_FOUNDATIONS.md](MATHEMATICAL_FOUNDATIONS.md).

- **Linear algebra:** versioned vector spaces, semantic retrieval/ranking, strict owner/workspace filtering and retrieval benchmarks.
  - A dependency-free, deterministic Python cosine-similarity backend now provides the CPU reference implementation and typed backend contract in `core/compute/`; it ranks vectors only and deliberately does not bypass document authorization or perform retrieval itself.
- **Probability:** calibrated task-specific confidence, evidence provenance, uncertainty tracking and safe abstention.
- **Optimization:** constrained planning and scheduling for cost, latency and resource budgets, with authorization and safety constraints treated as hard constraints.
- **Evaluation:** held-out benchmarks, reproducible baselines, calibration/quality metrics, performance profiling and human-reviewed promotion.

## Guardrails for self-improvement

- No autonomous production code edits, deployment, permission escalation or credential access.
- No production model-weight updates from raw private conversation logs.
- Research and candidate changes run in isolated workspaces with fixed resource/network limits.
- Human approval is required before installing skills, enabling capabilities, changing policies or deploying a new version.
- Preserve provenance, reproducible evaluation results, signed artifacts, rollback and an immutable audit trail.
- High-impact external actions require a fresh, scoped approval; approval cannot be inferred from a broad goal.

## Existing PR recovery map

The current repository contains overlapping, stacked and sometimes superseded PRs. Recover features bottom-up and consolidate them into the canonical runtime rather than merging every branch independently.

| Capability area | Existing PR lineage to reconcile | Integration rule |
|---|---|---|
| Specialist activation and workers | #1534–#1537; #1555, #1558, #1562, #1569 | Preserve approval gates, authenticated event inbox, explicit worker start and host-injected process isolation |
| Canonical launcher and Brain | #1562, #1569, #1577, #1578 | Keep `main.py` thin; compose shared services in runtime factories; reconcile duplicate provider/desktop branches |
| Knowledge Core | #1590 and older #807, #1355–#1376 | Workspace membership is not source authorization; enforce owner/workspace ACLs and parser/storage lifecycle |
| Release readiness | #1591 | Keep every gate evidence-backed; no percentage or production-ready claim without exact-head CI and acceptance evidence |
| Intelligence research | #1593 | Use benchmarked capability research; do not claim AGI/ASI from roadmap or persona behavior |
| Privacy-aware routing | #1594 | Classification, consent and provider availability must be enforced at the actual provider call site |
| Feedback and learning | #1595 and #1380–#1389 | Explicit consent, owner-scoped records, revoke/delete, offline evaluation; no automatic production weight updates |
| Conversation and memory erasure | #1597–#1600 | Reconcile conversation, memory, OAuth, keys, exports and backup deletion into one account-erasure lifecycle |
| Skills and reusable workflows | #286–#298, #519, #545, #618, #737–#742 | Preserve source/license review, manifest approval, schema validation and high-risk action approval |
| Device companion | #531, #538, #604, #1091 and current device pairing/inference work | Reconcile metadata registry, capacity reservations and inference leases; do not confuse heartbeat with general task execution |

PR state changes over time. This table is a recovery index, not merge approval. On 25 December 2026, the launcher/Brain lineage #1577 is non-mergeable and far behind main; its compute backend and this roadmap are already present selectively, while its CLI diff removes newer mainline functionality. Do not merge that branch wholesale. Before recovering any other lineage, recheck its current base/head, exact-head CI, reviews, duplicate scope and dependency order.

### Additional branch reconciliation — 25 December 2026

- `feat/skill-worker-fencing` is 29 commits ahead and 2,333 behind current `main`. Its strict manifest validator is already byte-for-byte present on `main`. The branch's useful launch-lease work was selectively recovered: worker identity, lease expiry, monotonically increasing fencing tokens, fenced state transitions, and supervisor-confirmed interrupted-worker reconciliation. The recovered store remains metadata-only; it does not itself launch or sandbox a process. Uncertain work is not automatically replayed.
- `feat/hybrid-memory-retrieval` is 10 commits ahead and 2,383 behind. Its retriever uses an ACL-filtered candidate query, but its separate collective vault is not integrated with the current owner-erasure lifecycle and documents soft deletion rather than cryptographic erasure. Its cosine implementation also uses overflow-prone intermediate arithmetic. Do not import it wholesale; the current owner-scoped memory adapter and shared compute backend remain the canonical path.
- `feat/bounded-parallel-specialist-workers` is 3 commits ahead and 2,418 behind, with changes limited to the specialist worker and tests. The current mainline worker has since evolved substantially; compare its concurrency, lease, activation and cancellation invariants before any selective recovery.
- `phase100-durable-knowledge-indexing` is 196 commits ahead and 2,583 behind and changes dozens of runtime, approval, recovery, and launcher files. It is a capability reference, not a safe merge base.
- `feat/rust-pcap-guard` is 698 commits ahead and 1,619 behind with a broad unrelated diff. A Rust component should be evaluated and ported independently only if its operational need and platform acceptance are established.
- Exact branch-name searches found no CUDA, Triton, JAX or Mojo branch candidates. This is not proof that no such code exists in the full history or other refs.

The current skill launch lease store is still not connected to a production OS-isolated worker adapter. Keep that boundary explicit; approval metadata is not a sandbox.

## Release milestones

### M1 — dependable local assistant
- One canonical CLI/API/desktop application runtime.
- Provider setup, diagnostics, timeouts, cancellation and clear failure states.
- Owner-scoped conversation and memory lifecycle.
- Skills are discoverable, reviewed, permissioned and evaluated.
- Fresh-install and cross-platform acceptance tests pass.

### M2 — governed specialist workforce
- Specialist activation and tool authorization enforced at execution.
- Trusted process isolation, budgets, heartbeat, shutdown and recovery.
- Durable task lifecycle with idempotency, audit and unknown-outcome handling.
- No automatic replay of side-effecting work with an uncertain outcome.

### M3 — cloud and Windows companion
- OCI-hosted control plane with authenticated outbound device connections.
- Explicit pairing, revocation, per-device capability grants and task approvals.
- Windows executor restricted to approved workspaces and named capabilities.
- Cloud tasks continue while the PC is offline; device-bound work waits or expires.

### M4 — evidence-based adaptive assistant
- Consent-gated preference learning and procedural skill improvement.
- Cross-domain held-out evaluation and regression gates.
- Memory correction, retention and account-wide erasure verified end-to-end.
- Research, planning and decision-support quality measured against baselines.

### M5 — production release
- Exact-release CI, security review, backup/restore, signed artifacts, observability, incident response, capacity and cost tests.
- All release-gate requirements have accepted evidence.
- No open critical security or privacy blockers.

A milestone is complete only when its acceptance evidence is recorded. A merged PR or a passing unit test alone is not production readiness.


### Additional historical branch review — 25 December 2026 (main 9457ce0fae54)

A fresh paginated branch review compared selected capability branches against the current canonical mainline. These comparisons are triage evidence, not merge approval:

- `feat/atomic-device-resource-reservations-v2`: 20 commits ahead / 2,336 behind, with a broad diff across device pairing, reservations, scheduling, providers and API. Main already has later reservation fencing and encrypted operation journaling. Do not merge the branch; use it only to identify isolated invariants demonstrably missing from the current coordinator.
- `feat/central-authorization-gateway`: 111 ahead / 1,598 behind, with broad changes to workload identity, delegation, authorization, task runtime and approval. Current main has newer security and runtime contracts; reconcile specific policy gaps rather than transplanting this branch.
- `feat/collective-memory-vault`: 5 ahead / 2,387 behind. It is a separate memory subsystem and is not integrated with the current owner-erasure fence. Do not introduce a second memory authority or collective store without a reviewed ownership, consent, provenance and erasure design.
- `feat/anthropic-native-provider`: 15 ahead / 2,376 behind. The branch adds a bounded Messages/SSE adapter and factory registration, but current main deliberately restricts cloud authorization to the hybrid gateway path. Directly registering another cloud provider would bypass the request-bound consent gap. Keep the adapter unported until cloud authorization is enforced at every provider dispatch boundary.
- `feat/cloudflare-codemode-adapter`: 287 ahead / 1,623 behind and changes a broad execution-grant/API/runtime/TypeScript surface. It is not a safe wholesale merge. Revisit only after the canonical execution-grant and parent-owned broker contracts are finalized.
- `feat/bounded-parallel-specialist-workers`: 3 ahead / 2,422 behind. Its narrow worker/test diff must be compared against current lease, cancellation, activation and bounded-result invariants before selective recovery.

The current `main.py` remains a lazy dispatcher for terminal, desktop, web and CLI; no domain logic should be moved into it. The provider isolation implementation explicitly does not enforce per-child OS memory limits or fleet-wide process quotas. Issue #562 therefore remains open. Issue #576 remains fail-closed: the authenticated inference create route returns 503 while the owner-authorized, crash-recoverable pre-claim reservation coordinator is missing.

At this review, the exact main-head push had 18 workflow runs, all queued or pending; no exact-head green matrix was observed. This entry records an audit snapshot only and does not certify production readiness.


### Worker isolation and historical branch reconciliation — 25 December 2026

Current-main verification confirms two distinct execution boundaries that must not be conflated:

1. `providers/isolated_ollama.py` is a real spawned child boundary for the exact built-in Ollama provider, with parent-owned inference lease/cancellation, monotonic deadline, bounded JSON IPC and terminate/kill cleanup. It is not yet an OS resource sandbox: no per-child RSS/virtual-memory cap or fleet-wide process quota is enforced.
2. `automation/worker_process_manager.py` is an injected lifecycle contract for specialist workers. Its current adapter receives a nested closure over the supervisor/runtime; this is not a spawn-safe production bootstrap contract. No production claim should be made until this is replaced by a validated serializable worker descriptor, packaged top-level bootstrap and authenticated parent-owned IPC/broker.

Historical worker branch comparisons:

- `feat/posix-worker-host-bootstrap`: 387 commits ahead / 1,583 behind; broad 100+ file diff. Reference only; do not merge wholesale.
- `feat/supervised-sandbox-worker-process`: 1,023 ahead / 2,263 behind; broad runtime/security diff. Reference only; do not merge wholesale.
- `feat/wi-6u13d-production-postgres-worker-runtime`: 595 ahead / 1,599 behind; broad PostgreSQL/runtime/security diff. Evaluate only if the current single-host SQLite deployment requirements change; no automatic backend migration.

The current worker isolation issue remains open pending OS-specific resource enforcement, fleet admission, spawn-safe startup, authenticated readiness/IPC, cancellation and crash acceptance across Linux/Windows/macOS, and exact-head CI. The latest observed workflow set for main commit `b896544a7aedf0d6b2b216c73703426c6374097a` was queued; previous-head runs included cancellations. Neither state constitutes passing evidence.


### Exact-head CI and open-work reconciliation — 25 December 2026

Canonical `main` was rechecked at `cf782c19ef19304ff9d5376d757333cd13a7738f`. The GitHub Actions push query returned 18 workflow runs: all 18 were queued or pending and none had a completed conclusion at the time of inspection. This is not a passing CI result. Recheck the exact head before any release decision.

The open-PR inventory was refreshed (first 100 open PRs, most recently updated first). It includes overlapping historical runtime, worker, authorization, memory-erasure, reservation and learning proposals, plus dependency updates. These remain review candidates, not merge instructions. Continue comparing each PR's exact base/head, file scope, security contracts and current-main coverage before selective recovery; do not bulk-merge stacked branches or change PR state without explicit authorization.

Branch-name searches were also refreshed for CUDA, Triton and Rust-related candidates. No CUDA-named branch was returned; Triton search results were fuzzy and did not establish a Triton implementation; no Rust-named branch was returned by the Rust query. This is a limited branch-name search, not proof that those technologies are absent from repository history. No new language/runtime dependency should be added without a concrete measured workload, platform support, maintenance owner and acceptance benchmark.

The immediate blockers remain unchanged: owner-authorized pre-claim reservation admission (#576), spawn-safe specialist process startup and OS-enforced resource controls (#562), complete account-wide erasure, and request-bound cloud authorization. Keep affected routes fail-closed until end-to-end acceptance evidence exists. Everyday adaptation remains consent-controlled memory, feedback, retrieval and reviewed skill updates—not automatic foundation-model weight training.
