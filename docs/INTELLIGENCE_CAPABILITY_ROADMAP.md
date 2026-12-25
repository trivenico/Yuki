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
