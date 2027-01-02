# Yuki engineering checkpoint — 2 January 2027

**Branch:** `main`  
**Verified base commit:** `9527e9fab1095f49f1a2f1588754c885c836268d`  
**Purpose:** durable, evidence-based snapshot of release blockers and integration priorities. This document is not a production-readiness declaration.

## Executive status

Yuki has substantial modular foundations for chat, authenticated APIs, device pairing, encrypted inference jobs, worker execution primitives, specialist orchestration, skill packs, memory/learning, and desktop/web surfaces. The application is not yet demonstrated as a production-ready end-to-end assistant.

The critical distinction is between a module existing and a complete user journey being safely composed, packaged, tested, recoverable, and supported on the target operating systems.

## Verified release blockers

### 1. Inference admission and reservation lifecycle

- With production reservation enforcement configured, `POST /v1/inference/jobs` deliberately returns `503 reservation_bound_admission_unavailable` before creating a job.
- Worker claims require an exact active reservation ID and fencing generation.
- Reservation renewals remain coupled to a live worker claim.
- The existing encrypted reservation-operation journal requires a live claim for reserve/bind/renew; removing that check globally would weaken the lease boundary and is not an acceptable fix.
- The missing component is a distinct, host-authorized pre-claim coordinator. It must bind an authenticated owner, queued job, paired/online device, trusted server-side resource policy, operation kind, and stable idempotency key. It must persist encrypted intent before provider mutation, persist the exact provider outcome, bind the exact reservation generation, and recover ambiguous cross-database crash boundaries.
- Pairing/jobs and reservation state live in separate SQLite stores. Do not claim distributed atomicity; implement a recoverable saga with explicit lock ordering, idempotency, cancellation/revocation handling, and fault-injection tests.

**Release rule:** keep inference admission fail-closed until reserve-before-claim, exact-generation binding, restart recovery, cancellation/revocation races, owner isolation, and supported-platform CI pass.

### 2. Worker host and lifecycle

The local inference worker and supervisor exist as composable components. The API launcher composes encrypted inference services but does not start a worker supervisor. The installed CLI currently exposes `yuki` and `yuki-db-migrate`; there is no supported standalone worker-host command.

A production host still needs trusted enrollment and credential resolution, bounded process supervision, health/readiness, graceful shutdown, cancellation propagation, lease-loss handling, deterministic cleanup, restart recovery, and an explicit packaging/CLI contract. Local owner labels in a credential vault are not proof of authenticated owner authority.

The worker child must not receive database handles or authority it does not need. It must not publish results after cancellation, deadline expiry, or lease loss.

### 3. Windows private SQLite security

The current Windows SQLite path guard intentionally fails closed with `windows_acl_guarded_sqlite_unavailable`. Do not bypass this guard to make CI green.

The implementation needs protected DACL and parent-chain validation, reparse-point protection, stable file identity checks, a pinned database handle for the SQLite connection lifetime, protected WAL/SHM/journal sidecars, a shared guarded connection factory, TOCTOU-safe lifecycle, and tests on real non-elevated Windows runners.

### 4. Persistence and recovery

Issue #339 remains a release gate for transactionally safe task IDs and mutations, bounded race-safe memory/learning writes, explicit audit failure semantics, concurrency/process-crash/disk-full/permission/malformed-data/recovery tests, and backup/migration/retention/rollback evidence.

Autonomous self-upgrade promotion remains disabled until persistence integrity and isolated-worker acceptance are demonstrated.

### 5. Skills and specialist execution

The skill-pack implementation has safe parsing and metadata foundations. The remaining Agent Skills acceptance work includes clear unknown/incomplete runtime compatibility reporting and Windows/Linux conformance for malformed manifests, unsafe paths, updates, uninstall, and pinned provenance.

A catalog entry or skill manifest is not proof of executable capability. Every specialist needs a validated manifest, explicit activation, least-privilege grants, bounded budgets, cancellation/recovery, audit evidence, and deterministic tests.

## CI evidence and provenance

At the time of this checkpoint, the exact canonical `main` commit above had 17 push-triggered workflow runs, all queued. There were no completed conclusions in that snapshot. This is neither a passing nor failing completed CI result.

A separate historical commit, `5c1f7dd1826252fc2657928786a4c472a8325a4b`, was observed with 7 successful and 10 failed workflow runs. Comparing it with canonical `main` showed it was 130 commits behind and 0 commits ahead. Its failures are historical investigation leads, not current-main CI failures. Reproduce any suspected defect on the exact current commit before changing production behavior.

No local tests are claimed by this checkpoint.

## Open PR and branch reconciliation policy

No new PRs are to be created for this work. Do not merge a PR solely because GitHub reports it as mergeable. Historical branches are often hundreds or thousands of commits behind and may depend on older service, database, security, or API contracts.

Current review decisions include:

- Remote worker transport, reservation cancellation, resource profiles, POSIX worker fleet, and streaming stacks require selective reconciliation against current contracts; no wholesale merge.
- Memory erasure, cloud-consent, approval-bound sandbox, specialist activation, and learning stacks require end-to-end owner/consent/security composition and exact-head CI; no wholesale merge.
- OAuth/delegation, security alert outbox, PostgreSQL security monitor, and audit/runtime stacks require current-main semantic and migration review; no wholesale merge.
- Optional dependency PRs that change only requirements files are inconsistent with the current `pyproject.toml` optional extras. Align all manifests and run the relevant compatibility matrix before promotion.
- The Windows SQLite design documentation is already present on main; old implementations that do not pin handles or protect sidecars are not safe substitutes.

Branch inventory is not a file-by-file audit. A branch count or mergeability flag is not a security review.

## Intelligence capability direction

Yuki's AGI/ASI ambition is treated as a product capability target: increasingly general reasoning, reliable planning, memory, personalization, tool use, specialist collaboration, multimodal interaction, creative problem solving, and improved decision support. This is not a claim that current Yuki has achieved AGI or ASI.

Everyday conversations do not automatically retrain model weights. The safe improvement loop is consent-based owner memory, explicit corrections/preferences, provenance-aware retrieval, versioned skills, offline evaluation, and human-reviewed promotion. Model-weight training or updates are a separate opt-in, versioned process with held-out benchmarks, privacy review, rollback, and provenance.

Python remains the orchestration and policy control plane. TypeScript serves UI concerns. Rust/C++ and CUDA C++, Triton, JAX, Mojo/MAX are optional performance backends only when profiling proves a benefit. Keep a deterministic CPU fallback and do not make accelerator stacks mandatory for the target CPU-only system.

## Ordered engineering sequence

1. Complete the trusted pre-claim reservation coordinator and fault-injection recovery path without weakening worker claim fences.
2. Compose and package the supervised inference worker host; prove authenticated enrollment, cancellation, lease renewal, cleanup, and restart recovery.
3. Resolve Windows SQLite ACL/handle/sidecar protection and test it on real non-elevated Windows runners.
4. Close persistence concurrency, audit durability, backup/restore, and erasure acceptance.
5. Complete Agent Skills and specialist activation conformance across Windows and Linux.
6. Reconcile the existing security, learning, cloud-consent, sandbox, streaming, desktop, and provider PRs as small independently validated slices.
7. Obtain completed green exact-main CI, fresh-install/upgrade/restore/erasure evidence, and independent security review before declaring a production release.

## Entry-point contract

`main.py` remains the single lightweight dispatcher for supported Yuki surfaces. It must lazily dispatch to modular services; it must not become a monolithic implementation file. Add a command only when its trusted host composition and lifecycle actually exist and have tests.

---

**Checkpoint rule:** record code changes by commit SHA, CI results by exact commit and completed run, and capability status by acceptance evidence. Never equate a roadmap, catalog, merged PR, or model persona with a shipped capability.


## Follow-up branch inspection — 2 January 2027

A subsequent open-PR page inspection found 100 open PR records on the first GitHub API page; this is not a complete all-pages PR inventory. Representative stacks were inspected further:

- PR #1308 proposes a Linux worker service entrypoint. Its branch imports `automation.production_worker_runtime` and `core.production_security_runtime`, and packages a `yuki-worker` command. Those runtime modules and service files are absent from current main. This is therefore not a portable CLI-only change; it depends on an entire production PostgreSQL/security runtime composition and host bootstrap. Do not copy the entrypoint or add its script target without reconciling and validating those dependencies.
- PR #1602 proposes quality-gate and skill metadata changes. Current main already has the bounded recursive upstream metadata validator. The PR head's `core/skill_packs.py` does not include current main's `runtime_requirements` support, so merging that file would regress Agent Skills compatibility. Its test changes also alter specialist authorization-denial semantics and provider-selection contracts; inspect each against current main rather than transplanting the PR patch as a unit.
- PR #1604 is stacked on PR #1602's integration branch and is not an independent current-main fix.

These examples reinforce that historical PR changes must be reconciled by semantic slice, not merged by the GitHub mergeable flag. No code from these branches was copied or merged in this inspection.
