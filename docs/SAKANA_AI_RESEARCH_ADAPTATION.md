# Sakana AI research: practical adaptations for Yuki

Research review date: 2026-12-11

Status: architecture recommendation; this document does not claim that the proposed research loop is implemented.

## Executive assessment

Sakana AI's most transferable idea is not a large number of autonomous agents. It is a disciplined loop that combines specialist models, explicit experiment scaffolding, measurable evaluation, candidate lineage, and learning from failures. Yuki already has meaningful foundations for several parts of this loop. The missing work is primarily integration and trustworthy experiment provenance, not another agent catalog.

This review uses Sakana AI's public research pages and papers as inspiration. It does not assume their reported results will transfer directly to Yuki.

## Research themes and what they mean for Yuki

### 1. The Agentic Scientist: make the research process explicit

Sakana describes a scaffold that coordinates coding agents across ideation, implementation, experiments, ablations, evaluation, evidence generation, and technical writing. It emphasizes scripted evaluators and checks that an implementation actually tests the hypothesis. Its own write-up notes that earlier autonomous research systems could produce underdeveloped ideas and incorrect implementations.

**Yuki adaptation:** introduce a durable Research Experiment workflow with explicit stages:

1. Problem statement and falsifiable hypothesis.
2. Baseline selection and immutable evaluation-set version.
3. Candidate plan and bounded implementation task.
4. Isolated experiment execution.
5. Scripted evaluator and safety checks.
6. Independent review of evidence and interpretation.
7. Owner decision: reject, revise, or stage.
8. Versioned result, lineage, and rollback reference.

The experiment record must distinguish generated code from executed code, a successful command from a verified result, and evaluator output from human approval.

Existing building blocks:
- `automation/agent_coordinator.py` for bounded specialist task decomposition and dependency gating.
- `automation/task_runtime.py` for durable task execution and approval boundaries.
- `core/agent_execution_loop.py` for bounded model/tool turns.
- `evaluation/` for benchmark definitions, scoring, comparison, and run persistence.
- `docs/SELF_EVOLUTION_ENGINE_ARCHITECTURE.md` for candidate approval and promotion boundaries.

**Gap:** these components are not yet one end-to-end research experiment lifecycle. The first integration should connect them through a typed experiment record and immutable run provenance, not bypass them with a new autonomous executor.

### 2. ShinkaEvolve: search candidate solutions efficiently

ShinkaEvolve applies LLM-guided evolutionary search with adaptive sampling and novelty filtering. The transferable pattern is to retain multiple candidate variants, learn from measured outcomes, and avoid spending the full budget on near-duplicates.

**Yuki adaptation:** add a bounded candidate-search strategy for narrow, measurable tasks such as prompt templates, retrieval parameters, workflow ordering, or algorithm prototypes. Each candidate should record:
- parent candidate and content digest;
- mutation/operator and concise rationale;
- experiment budget and seed;
- novelty fingerprint;
- evaluator version and immutable dataset version;
- quality, safety, latency, and cost metrics;
- terminal disposition and reviewer decision.

Use a fixed sample/generation budget, deduplicate candidates, retain a Pareto frontier where quality/cost/safety trade-offs matter, and stop when the budget is exhausted or no measurable improvement appears.

Do not apply evolutionary search to permissions, security policy, production credentials, audit controls, or live deployment configuration. Those remain under normal engineering review.

### 3. Darwin Gödel Machine: preserve lineages, not uncontrolled self-editing

The Darwin Gödel Machine explores self-improving coding agents by maintaining an evolving lineage of agent variants and evaluating proposed changes. Its public results are research claims, not a guarantee that unconstrained self-modification is safe or useful in a different codebase.

**Yuki adaptation:** use the lineage concept only inside disposable experiment environments:
- candidate variants are immutable and content-addressed;
- every mutation is linked to a parent and an experiment;
- experiments run without production secrets or ambient host permissions;
- a candidate cannot change its evaluator, benchmark corpus, audit trail, or promotion policy;
- only a human-reviewed release process can move code into the main branch.

The self-evolution architecture document specifies owner approval, digest-bound promotion, monitoring, and rollback as target design; these are not yet implemented as an integrated promotion system. Yuki now has an initial experiment journal, but durable candidate registry/lineage and verified run-to-experiment linkage remain future work.

### 4. Collective intelligence and model orchestration

Sakana's work on multi-model orchestration and inference-time search suggests that different models can contribute complementary proposals or critiques. The useful unit is not the number of agents but whether their contributions are independent, bounded, and scored against the same objective.

**Yuki adaptation:** add optional multi-model evaluation for high-value tasks:
- one model proposes;
- a different model critiques assumptions and missing evidence;
- a deterministic evaluator checks executable outcomes;
- a reviewer summarizes disagreements and unresolved uncertainty.

Do not treat majority vote as truth. Preserve dissent, source evidence, model/provider identity, and evaluator results. Keep the current independent semantic verifier separate from the answer provider; a second model's agreement is not proof of factual correctness.

### 5. Alternative architectures and test-time scaling

Sakana's Continuous Thought Machines explore a different neural architecture, while AB-MCTS explores inference-time search and collective reasoning. These are research directions rather than drop-in software components.

**Yuki adaptation:** do not attempt to train a new foundation model or reproduce a custom neural architecture as an MVP dependency. First experiment with bounded inference-time candidate generation and deterministic scoring over existing providers. Only consider a custom architecture if a reproducible Yuki benchmark shows a clear need and the training/data/compute costs are justified.

## Existing Yuki foundations versus gaps

| Capability | Current foundation | Remaining integration |
|---|---|---|
| Specialist coordination | Bounded coordinator and task runtime | Research-stage workflow and experiment ownership |
| Learning from outcomes | Local task history and opt-in evolution observations | Verified lessons linked to source task/evaluation records |
| Benchmarking | Registry, evaluator, comparison, and run store | Trusted harness provenance and promotion-grade scorecards |
| Candidate governance | Proposed self-evolution architecture and approval concepts | Durable immutable candidate lineage and state transitions |
| Evidence and truthfulness | Answer grounding, evidence validation, semantic-verification provenance | Research claims tied to reproducible experiment artifacts |
| Isolation | Existing task/approval boundaries | Disposable, least-privilege experiment sandbox |
| Promotion/rollback | Architecture documented | Digest-bound staged promotion and monitored rollback integration |

Important limitation: current benchmark reports can be owner-supplied and unverified. Hashes prove report integrity, not that a model actually produced the output, that the timing/cost labels are true, or that the safety labels are correct. A research loop must not promote a candidate using unverified metrics alone.

## Recommended implementation order

### Phase A — Research experiment contract (initial slice implemented; integration remains)

Define a versioned experiment schema and store with:
- experiment ID, owner, objective, hypothesis, baseline, and status;
- candidate IDs and parent lineage;
- immutable benchmark/dataset/evaluator versions;
- task IDs, provider/model versions, prompt/config digests;
- execution environment identity and resource budget;
- artifact digests, metrics, safety findings, and evidence references;
- reviewer/owner decision and rollback target.

The initial evaluation/research_experiments.py journal provides bounded owner-scoped records, idempotent creation, candidate/parent digest references, and append-only hash-chained lifecycle events. When configured with the exact EvaluationRunStore instance, it verifies owner-scoped run retrieval and matches candidate ID, candidate artifact digest, and benchmark identity/digest as part of the later receipt-gated evaluated transition. EvaluationService now requires its server-resolved TrustedEvaluationAdapter to declare the exact candidate digest for experiment runs, persists that digest in the immutable evaluation-run record, and includes it in idempotency and integrity checks. Existing evaluation databases receive an additive nullable-column migration; legacy records without a candidate digest retain their prior integrity calculation and remain readable. Regression tests are authored but not run. Before an experiment can transition to `evaluated`, the journal now also requires the owner-scoped CandidateRegistry and retrieves the immutable stored artifact bytes, verifying their SHA-256 against the experiment digest. Missing artifacts, corrupt bytes, and digest mismatches fail closed. This establishes that the registered candidate bytes exist and match the evaluation's declared identity; it still does not independently authenticate the adapter's claim or prove candidate code executed in a trusted isolated environment. A first execution-receipt verification contract now exists in `evaluation/execution_receipts.py`: it requires a host-pinned Ed25519 key identity, canonical duplicate-free JSON, a one-time nonce, exact owner/experiment/candidate/benchmark/runner/config/manifest bindings, bounded timestamps, and output/metrics digests. It authenticates a signed statement and rejects stale, mismatched, malformed, or invalidly signed receipts. Regression tests are authored but not run. The durable `evaluation/execution_receipt_store.py` ledger issues single-use nonces bound to owner, experiment, candidate ID/digest, benchmark ID/version/digest, runner ID, operator-pinned key ID, runner-configuration digest, and manifest digest. Its public `verify_and_record` path accepts raw payload/signature bytes, resolves the key only from constructor-supplied operator-pinned Ed25519 public keys, verifies the exact expected contract, and then atomically consumes the nonce while inserting an immutable receipt row. SQLite triggers reject receipt-row updates and deletes; replayed, expired, mismatched, or untrusted-key receipts fail closed. Existing ledger databases receive additive nullable-column migrations; legacy challenge rows lack the new identity bindings and cannot be consumed as valid new-contract receipts. Receipt persistence is kept inside the verified public method rather than exposed as a caller-invokable typed-object write method. Regression coverage now includes runner/key identity mismatch and additive migration from the earlier ledger schema; tests are authored but have not been run. The immutable receipt row also preserves the signed runner version, runtime instance identity, and start timestamp, so the stored evidence retains the complete execution identity/timing claims rather than only the runner ID and completion time. Tests assert those fields survive persistence; tests remain unexecuted. The ledger now also exposes an exact-match successful-receipt lookup requiring receipt ID, owner, experiment, candidate and benchmark identities/digests, runner ID, key ID, runner-configuration digest, and manifest digest. It returns the immutable stored record or fails closed; it does not accept a loose 'any successful receipt' match. The experiment journal now requires that exact receipt reference before an experiment can enter `evaluated`. The journal accepts an explicitly configured receipt store plus operator-pinned runner ID, key ID, runner-configuration digest, and manifest digest; it does not invent defaults. The receipt ID is persisted on both the experiment and the hash-chained lifecycle event, with additive nullable-column migrations that preserve historical event digests. Existing evaluations without an exact receipt remain unevaluated. This binds evidence records together but still does not independently prove the runner's signed claims. A regression fixture now constructs an Ed25519-signed receipt against a one-time challenge, records it through the ledger verifier, transitions the matching experiment to `evaluated`, then reopens the journal and checks that both the evaluation-run ID and receipt ID survive its event-chain integrity verification. The fixture is authored but has not been executed. The journal now enforces the receipt gate for its `evaluated` transition, but the receipt store and runner policy are not yet composed through `main.py` or the production evaluation coordinator. The production `EvaluationService` previously attempted to mark an experiment `evaluated` from an ordinary benchmark report alone. That path has been removed: benchmark runs and idempotent replays now leave the experiment in `running`; only a separate journal transition supplied with a verified execution-receipt ID can complete it. A regression test asserts that a completed benchmark run does not populate either the evaluation-run or receipt linkage and does not append a lifecycle event. Tests are authored but remain unexecuted. No trusted runner is provisioned and candidate execution remains disabled. Remaining Phase A work includes production composition, coordinator/task integration, and full verification. Lifecycle transitions acquire the journal write transaction before validating the current experiment record and complete existing event chain. Evaluation-run, candidate-artifact, and exact receipt checks run against the locked row before a new event is appended, preventing stale preflight state from authorizing a later transition. A regression test tampers with a persisted event and asserts that the next transition fails closed. These tests remain unexecuted. The journal reuses the existing SQLite file-security convention and does not duplicate the task store.

### Phase B — Trusted experiment runner

Connect coordinator tasks to a host-provided isolated runner. No implicit worker startup. The runner receives a narrow experiment manifest, has no production secrets, and cannot access the owner filesystem or unrestricted network by default. It emits a signed or otherwise authenticated execution receipt that the evaluator can verify.

### Phase C — Candidate search

Implement a small, deterministic mutation/operator interface with hard limits on candidate count, generations, runtime, and cost. Add novelty filtering and parent-child lineage. Begin with prompt/retrieval/workflow candidates, not arbitrary self-modifying production code.

### Phase D — Multi-model review and Pareto selection

Optionally run independent proposal and critique models. Score candidates on a predeclared multi-objective rubric: task quality, factuality, security/privacy, authorization compliance, latency, and cost. Preserve conflicting assessments and do not let a model approve its own output.

### Phase E — Owner-controlled promotion

Require fresh approval bound to the exact candidate digest and evaluation report. Promote only low-risk artifacts initially, such as approved preferences or prompt templates. Code, dependency, permission, and deployment changes continue through engineering PR review and CI. Keep rollback automatic only for previously approved low-risk configuration, never for arbitrary generated code.

## Non-goals and safety constraints

- No unrestricted self-modification of Yuki's live codebase.
- No model-created permissions or self-approval.
- No autonomous production deployments.
- No benchmark-set contamination or evaluator self-modification.
- No treating model consensus, lexical frequency, or a hash as proof of correctness.
- No claim that Sakana's research results are reproduced by Yuki.

## Public references

- Sakana AI, The Agentic Scientist: https://pub.sakana.ai/agentic-scientist/
- Sakana AI, ShinkaEvolve: https://sakana.ai/shinka-evolve/
- Sakana AI, Recursive Self-Improvement Lab / Darwin Gödel Machine overview: https://sakana.ai/rsi-lab/
- Sakana AI, research and publications index: https://pub.sakana.ai/
- Sakana AI, Frontier Intelligence Group and alternative-paradigm research: https://sakana.ai/frontier-intelligence-group/
- Sakana AI, The AI Scientist v2 paper: https://pub.sakana.ai/ai-scientist-v2/paper/paper.pdf

## Recommendation

Continue Phase A by binding stored artifact bytes and immutable digests to trusted execution evidence. Candidate lineage and evaluation-run association are now implemented foundations, not yet a trusted isolated research runner or proof that candidate code executed.

### Receipt-to-evaluation-run binding: version 2 contract

The signed execution-receipt contract is now version 2 and binds the exact immutable evaluation-run ID. The run ID is included in the one-time challenge, canonical signed claims, durable challenge and receipt records, exact-match receipt lookup, and the journal's evaluated transition. The journal also includes the run ID in the evaluated lifecycle event hash, so the association is covered by its event-chain integrity check.

Existing SQLite ledgers receive additive nullable columns. Historical challenges and receipts remain unbound (NULL); no run ID is inferred or backfilled, and such legacy receipts cannot satisfy the version 2 exact-match lookup. The regression suite now covers signed run-ID mismatch, exact lookup, migration columns, and a successful receipt-to-run lifecycle fixture. These tests have been authored but have not been executed.

This closes the record-association gap; it does **not** establish that a runner's signed observations are truthful or prove operating-system isolation. Trusted candidate execution and promotion remain disabled until the authenticated runner control plane, host isolation enforcement, key custody, and full integration are implemented and verified.

### Run-bound execution coordinator

Added `evaluation.execution_coordinator.ResearchExecutionCoordinator` as an explicit control-plane service. It requires the exact journal, evaluation-run store, and receipt store instances already configured together; it refuses construction without an immutable candidate registry and operator-pinned runner policy. Challenge issuance is owner-scoped and checks the journal chain, evaluation-run integrity and candidate/benchmark bindings, plus the stored candidate artifact digest. Completion performs an exact successful-receipt lookup and then delegates to the journal transition, which repeats the critical run, artifact, and receipt checks under its write transaction. Exact retries of the same evaluated run/receipt are idempotent; mismatched retries fail closed.

This coordinator is a library boundary only. It is **not** wired into `main.py`, exposed through an HTTP API, or connected to an authenticated runner transport. No listener or runner is started. The existing observer mTLS server carries Docker host-observation evidence and is not an execution-receipt endpoint; do not reuse it as one without a distinct runner identity and owner/experiment authorization design. Coordinator regression tests have been authored but not executed.


### Authenticated research-runner receipt ingress (implemented boundary; not deployed)

The receipt path now has a dedicated `evaluation/research_runner_receipt_ingress.py` boundary, separate from the Docker observer transport:

- The TLS adapter must derive `AuthenticatedResearchRunnerPeer` from a successfully validated client certificate. The peer object carries the certificate SHA-256 fingerprint and a research-runner SPIFFE URI; neither value is accepted from request JSON or HTTP headers.
- `SQLiteResearchRunnerIdentityRegistry` provides a private, operator-managed certificate allowlist. Each active record binds one certificate fingerprint and SPIFFE identity to an owner, runner ID, and signing key ID. Explicit revocation immediately removes that identity from authorization. Registry provisioning remains an operator-only deployment responsibility.
- The ingress accepts a bounded, canonical JSON envelope containing only schema version, one-time challenge nonce, signed payload, and signature. Duplicate JSON keys, non-canonical encodings, oversized payloads, invalid signatures, and unknown/replayed challenges are rejected.
- The nonce resolves the server-persisted challenge. Owner, runner ID, and key ID must match the mTLS registry mapping before raw signed bytes are passed to `ExecutionReceiptStore.verify_and_record`. The store then checks all run, candidate, benchmark, runner-configuration, and manifest bindings and atomically consumes the nonce.
- The persisted challenge lookup does not authenticate a peer by itself. Authentication comes from the TLS adapter plus the independently provisioned identity registry.

This is an application ingress service, not a deployed HTTPS listener. It is not wired into `main.py`, does not provision certificates or signing keys, and does not start or trust a runner. A production adapter still needs certificate-chain validation, client-auth EKU and exact SPIFFE SAN checks, CRL/OCSP policy, bounded HTTP handling, network policy, lifecycle shutdown, and operator-managed key rotation. No candidate execution is enabled by this change. Regression tests are authored but have not been executed.


### Dedicated research-runner HTTPS/mTLS adapter (implemented, host-started only)

`api/research_runner_receipt_server.py` now provides a separate HTTPS listener adapter for `AuthenticatedResearchReceiptIngress`:

- Requires an explicit non-wildcard bind host, bounded port, existing server certificate/private-key, client CA, and client CRL files.
- Requires TLS client certificates, TLS 1.2 or newer, client-auth EKU, exactly one URI SAN matching the research-runner SPIFFE namespace, and OpenSSL leaf-certificate CRL checking.
- Enforces a dedicated receipt endpoint, JSON content type, a single bounded Content-Length, rejects transfer/content encodings and Expect, applies a request-body deadline, and limits concurrent request workers.
- Does not trust HTTP identity headers, does not expose GET/PUT/DELETE operations, and returns only receipt identifiers and digest metadata on success.
- Server construction binds the configured socket but does not call `serve_forever`; the embedding host must explicitly supervise startup, shutdown, health, and failure handling.

The adapter is not wired into `main.py` or ASGI lifespan, and no listener is started by imports or normal Yuki startup. CRL distribution/rotation, CA issuance, private-key custody, network policy, certificate expiry monitoring, and operational supervision remain deployment requirements. This implementation uses CRL checking; it does not implement OCSP. It also does not prove runner host isolation or that signed observations are truthful. Candidate execution remains disabled. Tests are authored but have not been run.


### Supervised research receipt listener lifecycle

Added `evaluation/research_runner_server_runtime.py` as an explicit host lifecycle primitive. It requires an already-bound server adapter with an in-loop readiness signal, starts a non-daemon serving thread only after `start()`, exposes lifecycle state and startup failure, supports bounded startup/shutdown waits, closes the listener exactly once, and is idempotent for repeated start/stop calls. It does not install signal handlers or register global `atexit` callbacks; the application host must own process shutdown ordering. The HTTPS adapter signals readiness only after its serving loop enters the poll cycle, avoiding the `BaseServer.shutdown()` precondition race. Tests are authored but not run.

The supervisor is not yet wired into `main.py`: the repository does not currently compose the complete candidate registry, evaluation-run store, receipt store, trusted runner policy, identity registry, and journal into a single operator-approved runtime. Enabling an ingress listener without those exact shared instances would create a misleading or unsafe partial integration. No listener is started by this commit, and candidate execution remains disabled.


### Idempotent research-runner receipt delivery

The authenticated receipt ingress now handles a lost-success-response retry without weakening one-time nonce consumption. First acceptance remains signature-, freshness-, challenge-, and nonce-checked in the receipt store's atomic write transaction. If a subsequent submission encounters the consumed nonce, the retry path returns the original immutable receipt only after checking the exact canonical payload digest, re-verifying its Ed25519 signature against the operator-pinned key, rechecking every challenge binding, and comparing all persisted receipt claims. The original accepted completion timestamp is used solely as the retry verification reference, so an identical retransmission is not rejected just because the normal first-submission freshness window has elapsed. Altered payloads or signatures cannot be treated as retries. Regression tests cover identical replay and tampered-payload rejection; tests remain unexecuted.


### Stable receipt-ingress error semantics

Receipt submission now separates invalid signed content from durable-ledger outages. Signature, schema, challenge, and replay rejections map to a stable client error response; unavailable receipt storage maps to a generic service-unavailable response. The HTTP adapter does not return exception strings, SQL details, signature diagnostics, or internal paths. A pure error-mapping regression test covers authorization failures, invalid receipts, malformed requests, ledger outages, and unexpected internal exceptions. Tests remain unexecuted.


### Runner revocation and concurrent receipt delivery

The authenticated ingress now re-reads the operator-managed runner identity registry immediately before attempting durable receipt acceptance. A mapping revoked or changed during envelope parsing and challenge resolution is rejected. This narrows, but does not eliminate, the cross-database race: the identity registry and receipt ledger are separate SQLite transactions, so operators must still treat revocation as a control-plane operation and stop/restart the listener when rotating its trust material.

The mTLS server loads its client CA and certificate-revocation list into an in-memory TLS context at construction. Replacing the CRL file alone does not refresh an already-running context; a supervised listener restart is required to load updated revocation material. The identity registry is queried per request and provides an additional live authorization check.

The receipt nonce is consumed under a SQLite write transaction. Concurrent exact retransmissions resolve through the immutable receipt lookup and must converge on the original receipt ID; altered payloads remain rejected. Regression coverage for concurrent retransmission and a registry revocation between the two authorization checks has been authored but not executed.


### Durable receipt recovery across process restarts

The receipt-ledger regression suite now covers recovery after reopening the SQLite store: the accepted immutable receipt remains retrievable by owner and nonce, an exact signed retransmission resolves to the original receipt ID, and the challenge remains in the consumed state. It also checks that an expired challenge remains marked expired after reopening the ledger. These tests are authored but have not been executed. This validates local SQLite persistence and retry semantics; it does not establish backup/restore readiness, multi-host coordination, or trusted runner execution.

### Monotonic runner identity revocation

The SQLite operator identity registry now serializes revocation with BEGIN IMMEDIATE, reads the active registration timestamp, and rejects a revocation timestamp earlier than registration. The authorization mapping remains active after a rejected backdated revocation; a valid revocation is committed atomically and immediately affects subsequent registry lookups. Regression coverage for backdated revocation and continued authorization has been authored but not executed. This protects registry timestamp ordering; it does not make the registry tamper-proof against an operator or attacker with direct database-file write access.


### Operator identity lifecycle audit trail

The SQLite research-runner registry now records registration and revocation as append-only lifecycle events in the same write transaction as the corresponding identity mutation. Event rows preserve the certificate fingerprint, SPIFFE identity, owner, runner ID, signing key ID, action, and operator-supplied event timestamp. Database triggers reject event updates and deletes, and a fingerprint index supports incident review. Registration or revocation rolls back if its audit event cannot be persisted.

This is an application-level audit trail, not tamper-proof external evidence: an actor with direct database/schema control can still alter or replace the database. The registry does not yet implement same-principal certificate rollover; its unique SPIFFE mapping means operators must provision a distinct SPIFFE identity for a replacement record until a reviewed schema migration and rollover protocol are implemented. Signing-key trust remains constructor-pinned in the receipt store, and the TLS CA/CRL remain loaded into the listener context at construction, so a key or certificate trust change still requires a coordinated supervised restart. No automatic rotation or runner execution is enabled.


### Hash-linked runner identity audit events

Lifecycle events now include a SHA-256 digest over their canonical event fields and the preceding event digest. Registration and revocation append to this chain in the same transaction as the identity mutation. A verifier checks the full local chain and fails closed on missing links or changed event contents. An additive migration anchors rows created by the earlier append-only implementation in event order; this recomputes hashes from the rows as found and does not prove that those pre-migration rows were historically untampered. The chain detects accidental or unsophisticated edits but is not independently tamper-proof: a database controller able to rewrite the entire event table can recompute it. Periodic signed external checkpoints remain necessary for stronger audit assurance.



### Same-principal research-runner certificate rollover

Added the opt-in `RotatingSQLiteResearchRunnerIdentityRegistry`. Its additive SQLite migration replaces the historical global SPIFFE uniqueness constraint with a partial unique index that permits one active certificate per SPIFFE principal while retaining revoked certificate rows. The migration runs under a write transaction and refuses to rebuild the table if another table has an inbound foreign-key reference.

The `rotate` operation serializes through `BEGIN IMMEDIATE`, verifies the existing local audit chain, requires the exact active old fingerprint and unchanged SPIFFE/owner/runner/signing-key mapping, rejects previously seen replacement fingerprints and backdated timestamps, then revokes the old certificate and registers the replacement in one transaction. It appends the corresponding revoked and registered hash-chain events atomically. A failed rotation leaves the prior identity active. The original registry class remains available for deployments that do not opt into the migrated schema.

This is certificate-only rollover: signing-key IDs must remain unchanged because `ExecutionReceiptStore` pins its Ed25519 keys at construction. The database transaction ensures there is no intermediate registry authorization gap, but it cannot make the independent TLS context and receipt store update atomically. Operators must stage the replacement certificate and CRL, perform a supervised listener restart to load TLS trust changes, and coordinate the registry rotation as a control-plane operation. A rollback is a new forward rotation to a newly issued certificate, never reactivation of a revoked fingerprint. No automatic rotation or runner execution is enabled. Regression tests cover legacy-schema migration, successful rollover, rollback on principal mismatch, timestamp ordering, fingerprint reuse rejection, and audit-chain preservation; tests are authored but have not been executed.
