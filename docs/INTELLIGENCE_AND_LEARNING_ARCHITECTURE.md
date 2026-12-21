# Intelligence, memory, and continual improvement architecture

**Status:** engineering target and acceptance contract; not a claim that Yuki has AGI or ASI.

Yuki should become a reliable, user-controlled assistant that improves its usefulness across conversations and tasks without silently changing foundation-model weights. The near-term implementation is a bounded intelligence runtime built from ordinary, testable services. AGI/ASI are long-term research ambitions, not present capabilities or a release criterion.

## Design principles

1. **Evidence before autonomy.** Every capability has explicit inputs, outputs, permissions, budgets, failure modes, and acceptance tests.
2. **Owner-scoped by construction.** Memory, preferences, approvals, task history, and retrieval are keyed to an authenticated owner. A conversation-supplied identifier is never authentication.
3. **Consent before learning.** User feedback may become a candidate preference or memory, but only an explicit policy permits persistence. Sensitive categories, secrets, credentials, and inferred sensitive traits are excluded.
4. **Reversible learning.** Every learned item has provenance, timestamps, confidence, scope, expiry/retention policy, and a user-visible correction/erasure path. Retrieval must honor revocation and erasure fences.
5. **No silent model-weight training.** Everyday interaction improves the user-specific knowledge layer (memory, retrieval indexes, preference records, task outcomes), not the underlying model parameters. Fine-tuning is a separate, opt-in, governed offline process with dataset consent, privacy review, evaluation, and rollback.
6. **Least privilege and bounded execution.** Plans are proposals. Tool calls require policy authorization, per-action approval where appropriate, resource budgets, deadlines, cancellation, audit, and idempotency controls.
7. **Evaluation gates every optimization.** Faster inference or a larger model is not an improvement if task success, privacy, safety, reliability, or cost regresses.

## Runtime architecture

The Python control plane owns orchestration and policy:

- **Identity and policy:** resolve the authenticated principal, enforce owner boundaries, consent, tool permissions, rate limits, and approval state.
- **Conversation service:** persist messages and generation state with optimistic concurrency, cancellation, and owner-work erasure fences.
- **Memory service:** extract candidate facts/preferences, apply consent and sensitivity filters, store versioned owner-scoped records, and support correction, expiry, and erasure.
- **Retrieval service:** retrieve only authorized records; rank by relevance, recency, confidence, and provenance; return source references and uncertainty.
- **Planner:** decompose requests into bounded steps with explicit preconditions, dependencies, budgets, and completion checks. A plan cannot grant itself permissions.
- **Specialist router:** map tasks to registered specialist capabilities using a versioned catalog. Specialist definitions are metadata, not independently privileged agents. Dispatch is limited by the same policy engine.
- **Tool gateway:** validate schemas, destination allowlists, credentials, approval, deadlines, output limits, and audit context before calling external systems.
- **Task engine:** durable queue, leases, idempotency, cancellation, bounded retries, and recovery. Side-effecting tasks must not be replayed after an uncertain outcome.
- **Evaluation and feedback:** capture task outcome, user correction, latency, token/resource cost, tool errors, and policy decisions without retaining unnecessary content.

The service boundaries should be explicit Python protocols with deterministic unit tests. SQLite is suitable for local single-user deployments when migrations, file permissions, locking, backup, and recovery are tested. Multi-user or distributed deployments require a separately validated transactional database and queue design; local SQLite files must not be treated as a distributed coordination service.

## Continual improvement loop

1. Observe an interaction or task outcome under the active privacy policy.
2. Produce a **candidate** memory/preference with source provenance and a confidence estimate.
3. Reject secrets, unsupported inferences, sensitive personal data, and low-confidence candidates.
4. Apply the configured consent rule; do not silently convert a transient conversation into durable memory.
5. Persist an owner-scoped, versioned record with expiry and a correction/erasure handle.
6. Retrieve it only when relevant and authorized; disclose uncertainty and provenance when it materially affects an answer.
7. Incorporate explicit corrections and task outcomes into future ranking/prompt context.
8. Measure whether the change improves held-out task outcomes; roll back harmful or noisy changes.

This is retrieval- and context-based adaptation. It does not require retraining model weights on every conversation.

## Specialist capability model

A catalog of 100 specialist profiles is useful only if each profile is a bounded capability, not an autonomous privileged process. Each entry should define:

- stable capability ID and semantic version;
- supported task types and strict input/output schema;
- required permissions and data classifications;
- model/provider constraints and fallback behavior;
- maximum time, tokens, tool calls, and external spend;
- cancellation and idempotency semantics;
- owner-scoped audit requirements;
- deterministic tests and benchmark cases.

The planner/router may select a specialist, but the policy gateway independently authorizes every tool action. No specialist can change its own permissions, approve its own execution, or access another owner's memory.

## Execution isolation gate

External or imported skill code must not run in the application process. Before enabling it, a trusted host-side launcher must verify:

- authenticated actor and current one-shot invocation approval;
- exact immutable skill/resource digest and approved sandbox profile;
- host-observed runtime identity and enforcement evidence (not worker-supplied claims or Docker diagnostic JSON);
- no host credentials or unrelated owner data in the execution environment;
- resource, network, filesystem, process, output, and wall-clock limits;
- cancellation that terminates the actual execution boundary;
- actor-attributed durable audit and teardown evidence;
- no automatic replay after a crash or ambiguous side effect.

Until all controls are implemented and adversarially tested, imported skills remain data-only and the durable worker must not be described as an isolated executor.

## Language and acceleration policy

- **Python:** canonical orchestration, memory, policy, retrieval, evaluation, and service APIs.
- **TypeScript:** desktop/web UI and typed client contracts.
- **Rust:** small native security-sensitive helpers only where a clear process boundary or memory-safety benefit is demonstrated.
- **C++/CUDA, Triton, JAX, Mojo/MAX:** optional inference, kernels, or batch acceleration after profiling identifies a measured bottleneck and a maintained deployment path exists.

Do not introduce multiple implementations of the same policy or business logic. Accelerators must have a Python reference implementation, numerical/correctness tests, supported hardware fallbacks, reproducible benchmarks, and a documented build/release matrix. Hardware-specific code must never become a prerequisite for core correctness.

## Required evaluations

| Area | Minimum measurable gate |
|---|---|
| Memory correctness | owner isolation, provenance, correction, expiry, revocation, erasure, restart recovery |
| Retrieval quality | precision/recall on a versioned, privacy-safe evaluation set; citation/provenance coverage |
| Preference learning | explicit consent, sensitivity rejection, false-positive rate, user correction success |
| Planning | task completion, invalid-step rate, budget adherence, safe stop/cancel behavior |
| Tool use | authorization bypass tests, schema validation, destination restrictions, audit completeness |
| Specialist routing | routing accuracy, fallback correctness, per-specialist permission isolation |
| Reliability | crash/restart recovery, idempotency, concurrency, timeout, and cancellation tests |
| Performance | p50/p95 latency, throughput, memory, token cost, and accelerator speedup against a baseline |
| Safety/privacy | cross-owner access tests, secret leakage tests, erasure completion, and red-team regressions |

Evaluation datasets must be consented or synthetic, versioned, access-controlled, and scrubbed of secrets. Report confidence intervals and failure slices; do not optimize a single aggregate score.

## Delivery order

1. Complete exact-head CI and production installation/recovery gates.
2. Finish authenticated owner identity, memory consent, correction, and erasure composition.
3. Finish isolated skill execution and CLI/desktop registry parity before enabling external skill execution.
4. Add versioned retrieval and preference-learning evaluations; keep automatic persistence disabled where consent is unresolved.
5. Integrate planner and specialist catalog behind policy and bounded task execution.
6. Add provider/model routing and performance benchmarks.
7. Introduce native accelerators only for measured hot paths.
8. Run operational readiness: observability, backup/restore, key rotation, incident response, upgrade/rollback, and security review.

## Release rule

A feature is complete only when implementation, migrations, tests, docs, telemetry, rollback, and security review are present. A green unit-test shard is not a production release. Do not advertise AGI/ASI, autonomous learning, full skill compatibility, or production readiness without evidence for the corresponding acceptance gates.
