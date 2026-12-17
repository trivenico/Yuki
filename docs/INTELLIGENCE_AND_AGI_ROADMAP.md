# Yuki Advanced Intelligence and ASI Research Roadmap

**Status:** research and engineering roadmap; not an AGI/ASI claim.

## Executive decision

Yuki will own its identity, durable state, memory policy, planning, model selection,
evaluation, permissions, approvals, and recovery. Foundation models are replaceable
inference engines. A stronger model may improve language reasoning, but it must not
become the authority for identity, permissions, persistence, or side effects.

The product goal is a capable personal assistant that degrades gracefully across
small local models, larger local models, cloud models, specialist models, and
deterministic operation without a model.

Artificial general intelligence (AGI) and artificial superintelligence (ASI) are
research concepts, not software features that can be enabled by adding a persona,
prompt, agent count, memory database, or model router. No current implementation
in this repository establishes either capability. Yuki must report evidence and
limitations rather than self-certify.

## Research basis

The Google DeepMind / ICML 2024 *Levels of AGI* framework is useful as a
comparative measurement reference: it separates capability performance,
generality, and autonomy and emphasizes ecologically valid benchmarks. Yuki's
long-term research ambition is ASI, but these measurement dimensions do not
establish a path to or evidence of superintelligence.

Reference: https://proceedings.mlr.press/v235/morris24b.html

Ollama documents local inference and an OpenAI-compatible API surface for local
and cloud models. Its compatibility is a transport/interface convenience, not
evidence that different models have equivalent context limits, tool behavior,
reasoning quality, or multimodal support.

References:
- https://github.com/ollama/ollama/blob/main/docs/api/introduction.mdx
- https://github.com/ollama/ollama/blob/main/docs/api/openai-compatibility.mdx

## Engineering principles

1. **Model independence:** Yuki's core workflows work without a configured model.
2. **Capability-based routing:** route by measured capability, context size,
   latency, resource budget, privacy class, cost ceiling, and explicit user policy.
3. **No implicit cloud fallback:** private/local-only tasks stay local or fail
   clearly. Cloud use requires explicit task-level authorization.
4. **Evidence-based claims:** distinguish provider configured, live-probed,
   inference-tested, benchmarked, and production-accepted states.
5. **Safe autonomy:** generated plans and tool calls are untrusted proposals.
   Authorization, approval, audit, and recovery remain in Yuki's trusted runtime.
6. **Continuous evaluation:** model upgrades and routing changes must pass
   versioned regression suites before promotion.
7. **Human-directed learning:** preference and outcome feedback are separately
   consented; no automatic weight updates or silent data export.

## Capability workstreams

### A. Native, model-independent intelligence

- Deterministic intent classification for stable commands.
- Bounded goal decomposition and dependency-aware plans.
- Persistent task state, idempotency, leases, cancellation, and recovery.
- Retrieval over authorized, owner-scoped knowledge.
- Evidence provenance and contradiction tracking.
- Policy-aware model routing and explicit degraded modes.

### B. Model-augmented reasoning

- Structured problem decomposition and explicit assumptions.
- Independent verification passes for high-impact outputs.
- Tool proposal validation against request-advertised schemas.
- Confidence calibration based on benchmarked outcomes, not self-reported model confidence.
- Context budgeting and summarization with source references.
- Specialist delegation only to approved, activated workers.

### C. Learning and adaptation

- Explicit preference feedback (pairwise choices and corrections).
- Task outcome ledger with success criteria and user confirmation.
- Offline evaluation datasets with provenance, consent, retention, and deletion.
- Optional supervised fine-tuning or preference optimization in a separate
  training pipeline with data review, reproducible runs, model cards, and rollback.
- No online self-modification of production weights.

### D. Advanced capability evaluation

Evaluate separate cognitive/task domains such as language, quantitative reasoning,
coding, planning, tool use, memory, perception, and novel-task adaptation. Report:
- benchmark suite and immutable version;
- model/provider identity and exact configuration;
- task count, pass count, and failure categories;
- held-out/generalization performance;
- latency, cost, and resource use;
- safety and policy violations;
- reproducibility and confidence intervals where appropriate.

Do not convert these measures into a claim of AGI. Report performance, breadth,
and the policy ceiling for autonomy separately.

### F. User-visible capability scorecard

The requested improvements—learning ability, memory, processing speed, analysis,
decision quality, problem solving, creativity, and human benefit—must be measured
as separate outcomes rather than described as a single intelligence level.

| Capability | Evaluation signal | Release gate |
|---|---|---|
| Learning | Held-out task improvement after consented feedback; compare against a no-feedback baseline | Reproducible offline evaluation; no regression in safety or privacy |
| Memory | Retrieval precision/recall, source attribution, stale-memory rate, deletion/forget verification | Owner isolation, consent enforcement, verified deletion and restore tests |
| Processing speed | End-to-end p50/p95 latency, throughput, cancellation responsiveness, CPU/RAM/VRAM | Hardware-labelled benchmark; no quality or policy regression |
| Analysis and decisions | Accuracy on versioned tasks, calibration, abstention quality, decision reversals after new evidence | Independent verification for high-impact actions; human approval where required |
| Problem solving | Goal completion, plan validity, recovery rate, tool-call correctness, cost per completed task | Held-out multi-step tasks with bounded execution and rollback |
| Creativity and innovation | Blind human ratings for novelty, usefulness, feasibility, and originality | Human review; clearly separate generated suggestions from verified facts |
| Human benefit | User-confirmed time saved, task completion, accessibility, error reduction, user satisfaction | Opt-in measurement, privacy-preserving aggregation, monitor adverse outcomes |

Every benchmark report must include the tested model/runtime version, dataset
provenance, task distribution, baseline, sample size, confidence intervals where
appropriate, hardware, latency/cost, failures, and safety outcomes. Scores must
not be combined into a self-awarded AGI/ASI label. A benchmark improvement is not
permission to expand autonomy.

### E. ASI research track — long-term ambition

ASI research is exploratory and should remain isolated from production authority.
Candidate research areas include scalable oversight, robust evaluation under
distribution shift, interpretability, uncertainty estimation, adversarial
robustness, safe delegation, and corrigibility. There is no validated engineering
recipe for producing ASI, and no benchmark currently lets Yuki claim it.

Research prototypes must run in isolated environments with synthetic or
consented data, strict resource budgets, immutable experiment records, and
human review. They must never gain broader production permissions by virtue of
their research status or benchmark score.

## Local and cloud execution strategy

- **No model:** native commands, planning proposals, local task inspection,
  approvals, deterministic workflows, and authorized local retrieval.
- **Small local model:** classification, extraction, short summaries, simple
  drafting, and constrained task decomposition after quality testing.
- **Larger local model:** complex coding/reasoning where hardware and measured
  quality justify it.
- **Cloud model:** only for explicitly allowed tasks and data classifications.
- **Specialist model:** vision, speech, embeddings, reranking, or other narrow
  modalities through separately tested adapters.

The current provider factory already supports offline, Ollama, OpenAI-compatible,
Gemini CLI, llama.cpp, Unsloth-compatible local endpoints, and explicit Hybrid
routing. Existing Hybrid behavior is local-first and only routes named task
classes to cloud. This roadmap extends those contracts; it does not replace them
with a second router.

## Delivery order

1. Finish the active integration lineage and exact-head CI.
2. Complete provider capability metadata, live health, bounded timeouts,
   cancellation, and privacy-aware route decisions.
3. Connect the authenticated Knowledge Core host dependencies before exposing
   retrieval to model context.
4. Complete specialist activation, task execution, result validation, and
   lifecycle parity across CLI, desktop, and web.
5. Connect consented feedback to durable task outcomes and versioned evaluation.
6. Add benchmark suites and model promotion gates.
7. Run local/cloud interoperability and degraded-mode acceptance on supported OSes.
8. Keep ASI research prototypes separate from production runtime.

## Current command

python main.py intelligence status

This is a read-only inventory. It does not make provider requests, execute tools,
enable cloud routing, or classify Yuki as AGI/ASI.


## Advanced assistant capability program — engineering work packages

This section translates the requested advanced-assistant qualities into concrete,
bounded engineering work in service of Yuki's long-term ASI research ambition.
These work packages improve usefulness and reliability; they do not establish
that ASI is achievable by this plan or that Yuki has it.

### 1. Advanced learning and adaptation

**Build**
- Bind corrections, pairwise preferences, and verified task outcomes to the
  authenticated owner and a declared task family.
- Keep local-learning consent separate from model-training consent.
- Add consent revocation, account deletion, retention expiry, and backup
  deletion propagation as one lifecycle with auditable completion evidence.
- Create a reviewed, versioned offline dataset export with provenance,
  minimization, secret/PII screening, deduplication, and human approval.
- Evaluate candidate models on held-out tasks before promotion; preserve
  rollback to the last accepted model.

**Measure:** held-out improvement over a no-feedback baseline, regressions by
task family, privacy incidents, deletion completion, and reproducibility.

**Never:** silently train on conversations, update production weights online,
or treat consent for feedback storage as consent for training.

### 2. Greater, trustworthy memory

**Build**
- Separate short-lived conversation context, durable user-approved memories,
  task/workflow state, and indexed knowledge sources.
- Attach owner/workspace scope, provenance, timestamps, sensitivity, retention,
  and deletion lineage to every durable memory record.
- Add hybrid lexical/vector retrieval only after Knowledge Core authorization,
  workspace resolution, source verification, and private storage are composed.
- Add contradiction/staleness detection, source citations, bounded context
  assembly, and user-visible memory inspection/correction.
- Verify deletion across active stores, indexes, caches, and backup expiry.

**Measure:** retrieval precision/recall, citation correctness, stale-memory rate,
cross-owner isolation, context-token efficiency, and deletion/restore tests.

### 3. Faster processing and analysis

**Build**
- Benchmark end-to-end latency by task family and provider, including queue
  wait, retrieval, inference, tool execution, and verification.
- Record p50/p95 latency, throughput, cancellation time, CPU/RAM/VRAM, tokens,
  and cost with hardware and model identity.
- Add bounded concurrency, backpressure, request deadlines, cancellation,
  caching with authorization-aware keys, and graceful degradation.
- Route using measured capability, context fit, privacy, quality, resource
  budget, latency, and cost—not provider labels or catalog readiness alone.

**Measure:** p50/p95, throughput, resource use, cost per successful task, and
quality/safety parity against a fixed baseline.

### 4. Better decisions and judgment

**Build**
- Represent material decisions with goals, constraints, evidence, assumptions,
  alternatives, uncertainty, and reversible/irreversible impact.
- Require independent verification and explicit human approval for high-impact
  external side effects.
- Add calibrated abstention, contradiction checks, policy enforcement, and
  decision audit trails.
- Keep authorization outside model-generated plans and tool arguments.

**Measure:** decision accuracy, calibration error, appropriate abstention,
unsupported-claim rate, policy violations, and recovery after new evidence.

### 5. Advanced problem solving

**Build**
- Add bounded hierarchical planning with explicit dependencies, budgets,
  deadlines, checkpoints, and cancellation.
- Use specialist delegation only to approved workers with least privilege,
  owner-bound task context, typed contracts, and validated results.
- Add evidence-backed completion criteria, retry classification, lease fencing,
  idempotency, crash recovery, and compensating actions.
- Keep sandboxed execution opt-in and unavailable until independently validated
  OS isolation, resource quotas, filesystem/network controls, and escape tests.

**Measure:** held-out multi-step task success, plan validity, recovery rate,
duplicate side effects, tool correctness, and cost per verified completion.

### 6. Creativity and innovation

**Build**
- Support divergent idea generation followed by feasibility, novelty, safety,
  and evidence review.
- Separate brainstorming hypotheses from verified facts and executable plans.
- Compare candidate solutions against baselines and preserve human selection.
- Add optional multimodal inputs only through permissioned, bounded adapters.

**Measure:** blind human ratings for novelty, usefulness, feasibility, originality,
and factuality; record disagreement and downstream outcomes.

### 7. Human benefit and responsible deployment

**Build**
- Measure opt-in user-confirmed time saved, accessibility, task completion,
  error reduction, and satisfaction.
- Provide clear controls for consent, memory inspection, deletion, autonomy,
  cloud use, microphone/camera use, and external side effects.
- Add abuse monitoring, incident response, safe shutdown, rollback, and
  accessible explanations of failures and limitations.

**Measure:** user-confirmed benefit, adverse outcomes, complaint rate, accessibility
task success, privacy/security incidents, and recovery time.

## Capability maturity and promotion gates

| Stage | Deliverable | Promotion requirement |
|---|---|---|
| 0 — Foundations | Authentication, owner scope, consent, durable state, audit | Isolation and deletion tests |
| 1 — Reliable assistant | Planning, retrieval, provider routing, tool contracts | Exact-head integration and security suites |
| 2 — Adaptive assistant | Feedback/outcome lifecycle and offline evaluation | Reviewed data, held-out gains, rollback proof |
| 3 — Efficient assistant | Benchmarked routing, caching, concurrency and degradation | Reproducible latency/resource benchmarks without quality regression |
| 4 — Advanced problem solver | Specialist orchestration, verification and recovery | Held-out end-to-end tasks and least-privilege audit |
| 5 — Research track | Generalization, oversight, interpretability and robustness experiments | Isolated experiments, independent review, no production privilege escalation |

A stage is not complete because code exists or a PR is open. It requires passing
tests on the exact commit, security review where relevant, operational evidence,
and documented limitations. No stage confers AGI/ASI status or automatically
expands autonomy.

## Immediate implementation backlog

1. Add account-deletion hooks and backup-retention/deletion verification for
   owner learning and memory stores.
2. Add trusted task-family metadata to durable task records and learning events.
3. Add a chat feedback UI using the existing authenticated preference endpoint.
4. Complete Knowledge Core workspace/auth/source-verification composition before
   enabling retrieval in model context.
5. Add benchmark harnesses for task success, memory retrieval, decision quality,
   latency, resource use, and creativity review.
6. Add model promotion/rollback records and reproducible offline evaluation.
7. Finish specialist lifecycle parity, supervised recovery, and verified outputs.
8. Complete fresh-install, backup/restore, deployment, and security acceptance.

Track each work package in a dedicated PR with exact tests, acceptance criteria,
dependency links, and a concise changelog. Keep the canonical `main.py`
dispatcher thin; compose services in runtime modules and expose supported
operator workflows through `yuki_cli.py` and authenticated application APIs.


## Evaluation engine and candidate registry integration — 2026-12-16

The repository contains immutable content-addressed benchmark definitions,
bounded model evaluation, a built-in core smoke suite, owner-scoped idempotent
run storage, trusted server-side adapters with transport-enforced deadlines,
and deterministic comparison of recorded candidate reports.

The canonical CLI exposes a read-only inventory:

```bash
python main.py evaluation catalog
```

It lists benchmark identity and case metadata without loading providers,
calling a model, executing tools, or promoting candidates.

The hosted runtime optionally composes `AuthenticatedEvaluationAPI` when an
`EvaluationService` is injected. Its routes derive owner identity from the
bearer session and prevent callers from submitting provider/model identity or
reports.

A durable `EvaluationCandidateRegistry` now stores owner-scoped immutable
candidate IDs, provider/model identity, artifact SHA-256 digests, and
irreversible revocation in private SQLite. The
`RegisteredCandidateAdapterResolver` resolves only active candidates for the
authenticated owner, requires an explicit trusted `artifact_verifier` to
return literal `True` before adapter construction, and rejects adapter
provider/model identity mismatches. The verifier must hash the actual loaded
artifact bytes against the registered digest. `evaluation/artifact_verifier.py`
now provides a bounded local single-file SHA-256 verifier that rejects symlink
paths and path escapes, opens regular files without following the final
symlink, checks file identity and size, and hashes in bounded chunks.
Regression coverage includes digest mismatch, path escape, symlink, empty and
oversized files, and integration with candidate resolution. This helper alone
does not prove that a later model loader consumes the same bytes: production
composition must bind verification to immutable/content-addressed artifacts or
verify the exact open object consumed by inference. Multi-file model bundles
need a separately specified canonical manifest verifier. Registration remains
a trusted server/operator action; revocation blocks future resolutions but
does not cancel in-flight runs.

The run store records candidate IDs and provider/model identity. Retain the
candidate registry as the authoritative immutable mapping to artifact digests;
never reuse candidate IDs for different artifacts. See
`docs/EVALUATION_API_BOUNDARIES.md` for the complete trust boundary.

The built-in evaluator still uses coarse keyword assertions, response bounds,
runtime errors, and latency. It is not a semantic-quality, safety,
generalization, AGI, or ASI benchmark. Next work is deployment-level candidate
registry composition, artifact-verifier implementations for actual providers,
and independently reviewed semantic, generalization, safety, memory,
latency/resource, and human-benefit benchmarks. Evaluation must remain separate
from promotion; no score may expand production permissions or autonomy.

## Capability benchmark catalog implementation — 2026-12-16

The repository now exposes a read-only, unscored capability-dimension catalog
through:

```bash
python main.py intelligence benchmarks
```

The catalog defines nine separately measured dimensions: reasoning, learning,
memory, processing performance, decision quality, problem solving, creativity,
human benefit, and robustness/oversight. Each dimension specifies outcomes,
candidate metrics, evidence requirements, known measurement gaps, and remains
`not_assessed` with a null score until independently reviewed evidence exists.

The command does not load provider configuration, call a model, execute tools,
train weights, promote candidates, or expand autonomy. The overall intelligence
level remains `not_assessed`; AGI and ASI claims remain false. Scores, when
future benchmark integrations exist, cannot independently authorize production
promotion or broader permissions.

This is a measurement contract and engineering scaffold—not an intelligence
benchmark result, a scientific validation, or evidence of ASI.

## Polyglot engineering and model-independent adaptation strategy — 2026-12-16

Yuki may use multiple implementation languages, but every additional runtime
must solve a measured problem and preserve one canonical application contract.
The project must not become a collection of disconnected demos or require a
custom foundation-model training program before the assistant is useful.

### Language and runtime responsibilities

| Technology | Intended responsibility | Adoption gate |
|---|---|---|
| Python | Canonical application orchestration, provider adapters, planning, memory policy, APIs, evaluation and ML experimentation | Default implementation unless profiling or deployment evidence justifies another runtime |
| TypeScript | Web/desktop-facing application UI, typed client SDKs, operator console and realtime presentation | API schemas generated or validated against canonical server contracts |
| Rust | Long-running device/worker components, secure parsers, high-concurrency services and performance-sensitive native libraries | Stable protocol, cross-platform builds, memory-safety review and Python binding/IPC contract |
| C++ | Existing native inference/runtime integrations and specialized low-level libraries | Required by an upstream runtime or demonstrated native performance need; keep unsafe surface minimal |
| CUDA C++ | GPU kernels, custom operators and memory/compute optimization on supported NVIDIA hardware | Profile proves a bottleneck; reference implementation, numerical parity tests and supported fallback exist |
| Triton | Specialized GPU kernels and fused tensor operations | Benchmark against vendor/library baselines across supported shapes and hardware; no mandatory dependency for CPU/AMD/Apple users |
| JAX | Research experiments, differentiable algorithms and offline training/evaluation prototypes | Reproducible experiment environment, pinned versions, dataset provenance and isolated compute budget |
| Mojo / MAX | Optional accelerated inference or kernel experimentation as the ecosystem matures | Compatibility, licensing, operational support, reproducible benchmarks and a maintained fallback are demonstrated |

The Python application remains the source of truth for authorization, owner
scope, task state, audit, consent, approvals and model routing. Native modules
must not independently grant permissions, access secrets, or bypass task policy.

### Stable boundaries between languages

1. Define versioned JSON/HTTP or protobuf contracts for cross-process APIs;
   use typed schemas and compatibility tests rather than sharing mutable state.
2. Use narrow Python extension interfaces only for in-process compute kernels;
   avoid exposing Python objects or credentials to native code unnecessarily.
3. Keep device agents on an authenticated outbound protocol with bounded,
   typed task payloads. Do not introduce a general-purpose remote shell.
4. Pass artifact IDs and content digests across services, not arbitrary
   filesystem paths or mutable model directories.
5. Apply request deadlines, cancellation, size limits, backpressure, structured
   errors and trace IDs at every process boundary.
6. Pin compiler/toolchain versions and publish reproducible build metadata,
   SBOMs, signed release artifacts and platform-specific test evidence.
7. Preserve a tested CPU/reference implementation for accelerated operations;
   numerical drift and unsupported hardware must degrade safely.

### Everyday learning without continual foundation-model training

Yuki should become more useful from everyday conversations and tasks primarily
through non-parametric, inspectable adaptation:

- Retrieve only owner-authorized conversation context, approved memories and
  Knowledge Core sources with provenance and freshness metadata.
- Store explicit corrections and preference comparisons only under the
  appropriate consent scope.
- Record verified task outcomes and user-confirmed success criteria, not raw
  conversation transcripts by default.
- Adapt retrieval ranking, task templates, strategy selection and context
  assembly using bounded, reversible configuration or owner-scoped signals.
- Evaluate every proposed adaptation against a fixed regression suite and
  compare it with a no-adaptation baseline.
- Keep learned preferences advisory; they never override current instructions,
  security policy, privacy classification or explicit user choices.
- Provide inspection, correction, expiry, export and deletion paths for durable
  user data, including downstream indexes and backup-retention workflows.

This lets Yuki improve personalization and task selection without updating
foundation-model weights. It does not make a frozen model learn new general
knowledge or guarantee improved reasoning. New general capabilities still come
from model/provider upgrades, verified tools and retrieval, or a separately
reviewed offline model-development process.

### Optional offline model-development track

If future evidence justifies fine-tuning or preference optimization, it must be
a separate research pipeline—not a side effect of chat or task completion.
Require explicit model-training consent, approved minimized datasets,
provenance and license review, secret/PII screening, train/validation/test
separation, reproducible JAX/PyTorch experiments, independent safety and quality
evaluation, model cards, human promotion approval and rollback. No production
weight changes occur online, and revoking consent must trigger the documented
retention/deletion process for eligible source data and derived datasets.

### Implementation sequence

1. Keep Python as the only required runtime while finishing production gates.
2. Add TypeScript clients against the authenticated API contracts and test
   authorization parity with the server.
3. Complete the Windows companion/device protocol and OCI control-plane
   integration before adding another native execution surface.
4. Profile real workloads; add Rust or C++ only for measured service/runtime
   bottlenecks and publish cross-platform compatibility tests.
5. Add CUDA/Triton kernels only for measured GPU bottlenecks, with numerical
   parity and CPU fallback tests.
6. Use JAX for isolated research/evaluation experiments; promote no model or
   learned artifact without human review.
7. Reassess Mojo/MAX only when stable tooling and production support meet the
   same release gates as other native dependencies.

Success is measured by task completion quality, p50/p95 latency, throughput,
resource consumption, portability, failure recovery and maintainability—not by
the number of programming languages or agent profiles in the repository.


## Private single-owner deployment and adaptive intelligence boundary — 2026-12-16

Yuki's intended deployment is a private assistant for one human owner. Human
account signup is disabled in the canonical launcher; initial administrator
bootstrap is one-time, and startup rejects a legacy workspace containing more
than one account. Enrolled Windows and OCI machines are device principals, not
additional human users. Device pairing and revocation remain separate from
human authentication. Private single-owner operation does not remove owner
scoping, consent, authentication, audit, encryption, backup, deletion or
recovery requirements.

The learning reconciliation supervisor is opt-in and remains disabled by
default. Its SQLite maintenance lease is a single-host duplicate-start guard.
The lease database is separate from the workflow cursor and experience ledger;
therefore its generation is not atomically enforced by the learning-write and
cursor-advance transactions. A lease validity read is not a write fence. Do
not enable this supervisor across multiple application processes or hosts, and
do not describe the current mechanism as distributed leader election or
multi-instance-safe. A future implementation must either colocate lease,
cursor and learning-signal state under a transactionally fenced persistence
boundary or introduce a durable outbox/consumer design with equivalent
revocation and replay guarantees. It must include stale-holder race tests.

The exact PR #1595 head recorded in this roadmap snapshot was
`25cd277fe7cc1afa56930da0a52d7ae9a1eaaa4b`. The pull request is open, draft
and unmerged. Re-check the live PR head and exact-head GitHub Actions before
using this historical snapshot as release evidence; no green CI result is
claimed here. The next release gate is a complete
exact-head cross-platform CI pass, independent security review and verified
fresh-install/backup/restore behavior—not merely a mergeable PR state.

Everyday adaptation is deliberately model-independent: consented explicit
preferences, approved memory retrieval, verified outcomes, source-event
idempotency, and evaluated reversible strategy recommendations. These
mechanisms can improve personalization and task execution without continual
base-model training. They do not teach a frozen model new general knowledge,
prove autonomous general intelligence, or establish AGI/ASI. Any future model
training remains an isolated, consented, reproducible and human-reviewed
research process.

## Implementation stack and accelerator policy

Yuki should not require training a foundation model from scratch to become useful.
Reuse appropriately licensed, independently evaluated foundation models and build
Yuki's differentiating intelligence in its orchestration, memory, retrieval,
planning, verification, tools, personalization, and evaluation layers. This does
not mean that model capability improves automatically from every conversation:
only explicitly consented feedback may enter a reviewed learning pipeline, and
production model weights are immutable between approved releases.

Use each language/runtime where it earns its operational cost:

| Technology | Intended Yuki responsibility | Adoption gate |
|---|---|---|
| Python | Primary application, APIs, orchestration, evaluation, ML integration | Default implementation language; typed contracts and tests |
| TypeScript | Web workspace, desktop/web UI integration, typed client SDKs | Generated or contract-tested API schemas |
| Rust | High-assurance local services, parsers, sandbox boundaries, performance-sensitive utilities | Stable FFI/protocol boundary, fuzzing and cross-platform builds |
| C++ | Native inference/runtime integrations and hardware-specific kernels | Only where profiling proves a need; memory-safety review |
| CUDA C++ | NVIDIA GPU kernels and low-level accelerator integrations | Supported hardware matrix, deterministic correctness tests, measured speedup |
| Triton | GPU kernels for tensor-heavy operations | Benchmark against maintained framework kernels; bounded fallback |
| JAX | Research experiments, differentiable algorithms, training/evaluation prototypes | Reproducible environments and isolated experiment artifacts |
| Mojo / MAX | Experimental high-performance inference or kernels | Experimental feature flag until toolchain, compatibility and deployment support are proven |

Do not add all runtimes to the mandatory installation. Keep the base application
portable and Python-first; optional native/accelerator extras must be independently
versioned, capability-probed, signed where distributed, and safely unavailable
when the host lacks compatible hardware. Avoid maintaining duplicate kernels
without a measured workload and a maintenance owner.

### Learning without uncontrolled online weight updates

1. Persist conversation memory only under the owner's retention and consent policy.
2. Convert explicit corrections and confirmed task outcomes into typed, provenance-
   carrying feedback records; do not treat every utterance as training consent.
3. Separate preference memory, retrieval indexes, task history, and training
   datasets. Each has its own access, retention, export, and erasure lifecycle.
4. Evaluate retrieval, prompting, routing, and planning changes against fixed
   held-out tasks before considering any model adaptation.
5. If fine-tuning is justified, run it offline using a reviewed consented dataset,
   reproducible job specification, immutable base-model reference, evaluation
   gates, signed artifact metadata, and an explicit human promotion decision.
6. Keep the prior model and configuration available for rollback. Never allow a
   conversation, agent, benchmark score, or generated patch to deploy a model.

### Delivery sequence

- **Portable MVP:** complete and verify the Python control plane, Windows companion,
  authenticated API, owner-scoped storage, task recovery, memory controls, and
  installation/update lifecycle.
- **Production operations:** finish OCI service composition, database migrations
  and roles, TLS/secrets, monitoring, backups, restore drills, release provenance,
  incident response, and recovery exercises.
- **Measured intelligence:** ship benchmark runners, evaluation datasets with
  provenance, retrieval and memory quality metrics, latency/resource profiles,
  and model regression gates.
- **Optional acceleration:** introduce Rust/C++/CUDA/Triton/JAX/Mojo components
  only after a representative benchmark identifies a bottleneck and the fallback
  path is tested.
- **Long-horizon research:** isolated interpretability, oversight, robustness,
  and scalable-evaluation research. No research result grants production authority.

A release is production-ready only when the actual packaged application passes
its acceptance suite on supported Windows and OCI targets, its operational
controls have been exercised, and its evidence is attached to the exact release
commit. An open PR, a green unit-test workflow, a roadmap, or a configured
provider is not by itself production readiness.
