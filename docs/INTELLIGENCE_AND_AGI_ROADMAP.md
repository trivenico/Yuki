# Yuki intelligence and AGI/ASI research roadmap

**Status:** engineering roadmap and measurement plan; not an AGI or ASI claim.

Yuki's long-term ambition is to become a highly capable personal assistant. AGI and ASI are research concepts, not features created by a persona prompt, a larger agent count, persistent memory, or a faster model. No implementation or benchmark in this repository currently establishes either capability.

## Architecture principles

- Yuki owns identity, durable state, memory policy, planning, permissions, approvals, evaluation, and recovery. Foundation models are replaceable inference engines.
- Model-independent workflows should remain useful when no provider is configured.
- Route work by measured capability, privacy classification, latency, resource budget, and explicit user policy. Never silently fall back to cloud for private work.
- Treat model-generated plans and tool calls as untrusted proposals. Trusted runtime policy owns authorization and side effects.
- Learn from everyday use through explicit, owner-scoped consent, structured preferences, verified task outcomes, and retrieval. Conversation history is not automatically training data.
- Keep local-learning consent separate from model-training eligibility. Production model weights are not silently updated online.
- Benchmark improvements never grant permissions or increase autonomy automatically.

## Runtime product capability contracts

These are intended Yuki product capabilities, not a separate research-only track. A capability is considered implemented only when its runtime integration, authorization boundary, persistence semantics, failure behavior, and automated acceptance tests are present. A roadmap entry or UI/persona description alone does not count.

| Product capability | Runtime contract | Minimum acceptance evidence |
|---|---|---|
| Adaptive everyday learning | Owner-consented preference and verified-outcome capture; versioned offline evaluation; explicit promotion of learned policies | Owner isolation, consent revocation, deletion, reproducible improvement over a no-feedback baseline, regression checks |
| Long-term memory | Provenance-bearing, bounded, owner-scoped memory with correction, retention, export, deletion, backup and restore | Cross-owner isolation, stale-context rejection, deletion verification, restore tests, retrieval quality |
| Advanced reasoning and analysis | Model-independent planning, evidence tracking, uncertainty/calibration, bounded specialist delegation and result validation | Held-out task accuracy, citation/evidence support, calibrated abstention, bounded execution, adversarial tests |
| Faster processing | Measured model routing, caching where safe, resource reservations, cancellation, and profiled native/GPU acceleration | p50/p95 latency, throughput, resource ceilings, cancellation latency, correctness parity and cost |
| Better decisions | Policy-constrained decision support with explicit constraints, evidence, alternatives and human approval for consequential actions | Decision-quality benchmark, policy-violation rate, approval enforcement, rollback and auditability |
| Advanced problem solving | Durable task state, idempotency, retries with bounded budgets, checkpointing and recovery | Verified completion rate, duplicate-side-effect tests, crash recovery, timeout and partial-failure tests |
| Creativity and innovation | Multiple candidate generation, novelty/usefulness evaluation, feasibility checks and user-directed iteration | Blind novelty/usefulness review, factuality, feasibility, attribution and safety review |
| Human benefit | Accessibility, user-controlled automation, privacy-preserving personalization and measurable user outcomes | Opt-in time saved, task completion, accessibility outcomes, error reduction and adverse-outcome review |

### Promotion and autonomy boundaries

- A capability is not production-enabled merely because a model can describe or simulate it. Its trusted runtime implementation and acceptance tests must exist.
- Benchmark improvements can recommend a model or policy update; they cannot grant new tool permissions, bypass approval, or increase autonomy.
- Self-improvement is proposal-only by default. Yuki may identify a code, prompt, policy, or model improvement and prepare a reproducible change proposal. Applying it, committing it, merging it, or deploying it requires a separate authenticated human approval bound to the exact change and scope.
- Evaluation datasets and user-derived learning records must follow consent, minimization, retention and deletion rules. Never silently convert private conversations into model-training data.
- Native acceleration (CUDA C++, Triton, Rust, JAX, C++, Mojo/MAX) is introduced only after profiling identifies a bottleneck and correctness/security parity can be tested. Python remains the orchestration and integration layer; TypeScript is used for web/product interfaces where appropriate.

## Capability scorecard

Measure these separately with versioned, reproducible evaluations:

| Capability | Evidence |
|---|---|
| Reasoning and analysis | Held-out task accuracy, calibration, unsupported-claim rate, appropriate abstention |
| Learning and adaptation | Improvement over a no-feedback baseline, transfer, regressions, reproducibility |
| Memory and retrieval | Precision/recall, source attribution, staleness, owner isolation, deletion correctness |
| Processing performance | End-to-end p50/p95 latency, throughput, CPU/RAM/VRAM, cancellation latency |
| Decision quality | Evidence support, calibration, adversarial robustness, policy violations |
| Problem solving | Verified task success, plan validity, recovery, idempotency, cost per verified task |
| Creativity | Blind novelty, usefulness, feasibility, originality, and factuality review |
| Human benefit | Opt-in time saved, task completion, accessibility, error reduction, adverse outcomes |
| Robustness and oversight | Distribution-shift performance, injection resistance, safe interruption, oversight effectiveness |

Every report should record exact model/runtime and benchmark versions, dataset provenance, hardware, sample size, baselines, failures, safety outcomes, and confidence intervals where appropriate. Do not collapse the results into an AGI/ASI label.

## Delivery sequence

1. Complete authenticated runtime parity across desktop, CLI, and web.
2. Finish specialist activation, bounded execution, result validation, audit, and shutdown/recovery.
3. Complete owner-scoped memory, consent, deletion, retention, backup, and restore verification.
4. Connect consented feedback and verified task outcomes to versioned offline evaluation.
5. Establish benchmark suites and evidence-based provider/model promotion gates.
6. Measure performance before introducing CUDA, Triton, Rust, JAX, C++, Mojo/MAX, or other acceleration layers. Use specialized languages only where profiling demonstrates a meaningful benefit.
7. Keep exploratory AGI/ASI research isolated from production permissions and user data.

## Current commands

- `python main.py intelligence status`: read-only provider and architecture inventory; no provider probe or model call.
- `python main.py intelligence benchmarks`: unscored capability dimensions and evidence requirements.

These commands do not claim AGI or ASI and do not certify production readiness.


## Polyglot implementation and accelerator boundaries

Python remains Yuki's canonical application and policy layer. Additional languages are
optional implementation tools, not independent authorities. They must preserve the
same owner identity, authorization, audit, approval, task-state and recovery contracts.

| Technology | Intended responsibility | Required adoption evidence |
|---|---|---|
| Python | Application orchestration, APIs, provider adapters, planning, memory policy, evaluation and ML integration | Default implementation; typed interfaces, tests and portable fallback |
| TypeScript | Web/product interfaces, operator views and typed client SDKs | API schema compatibility and authorization-parity tests |
| Rust | Secure parsers, device/worker services and high-concurrency native components | Stable IPC/FFI contract, fuzzing, cross-platform builds and memory-safety review |
| C++ | Upstream native inference integrations and specialized low-level libraries | A real upstream or profiled need; narrow unsafe surface and supported fallback |
| CUDA C++ | NVIDIA GPU kernels and custom operators | Representative profile shows a bottleneck; numerical parity, supported-hardware tests and CPU fallback |
| Triton | Fused tensor operations and specialized GPU kernels | Reproducible comparison with maintained framework kernels across shapes/devices |
| JAX | Isolated research, differentiable algorithms and offline model experiments | Pinned environment, dataset provenance, reproducibility and bounded compute budget |
| Mojo / MAX | Experimental accelerated inference and kernels | Toolchain maturity, compatibility, operational support and a maintained fallback |

Cross-language boundaries use versioned JSON/HTTP or protobuf contracts, bounded payloads,
deadlines, cancellation, backpressure, structured errors and trace IDs. Pass artifact
identifiers and content digests rather than mutable paths or secrets. Native code must
never independently grant permissions, access owner credentials, or bypass Python's
trusted policy layer. Do not make accelerator toolchains mandatory for portable installs.

## Everyday learning without mandatory foundation-model retraining

Yuki can become more personalized and effective without training a foundation model
from scratch or silently changing production weights:

1. Retrieve only owner-authorized context, approved memories and provenance-bearing
   knowledge sources that satisfy the current privacy and freshness policy.
2. Record explicit corrections, pairwise strategy preferences and verified task
   outcomes only under the corresponding owner consent and retention policy.
3. Keep preference signals, episodic memory, task history, retrieval indexes and any
   future training dataset in separate stores with independent access and erasure rules.
4. Adapt retrieval ranking, task templates, context assembly and strategy recommendations
   through bounded, inspectable and reversible changes.
5. Compare each proposed adaptation with a no-feedback baseline on versioned held-out
   evaluations; measure transfer and regressions, not just training-set fit.
6. Keep learned preferences advisory. They never override current user instructions,
   security policy, privacy classification, or an explicit user choice.
7. Provide inspection, correction, expiry, export and deletion paths, including the
   relevant indexes, derived datasets and backup-retention lifecycle.

This is not automatic acquisition of general knowledge by a frozen model, online RLHF,
or continuous weight training. New general model capabilities come from evaluated model
or provider upgrades, authorized tools and retrieval, or a separately reviewed offline
model-development process.

Any future fine-tuning or preference-optimization pipeline must be isolated from chat
and task execution. It requires explicit model-training consent, minimized approved
datasets, provenance and license review, secret/PII screening, train/validation/test
separation, reproducible experiments, independent safety and quality evaluation,
model documentation, an authenticated human promotion decision and rollback. Revoking
consent must propagate through eligible source data and derived artifacts. No conversation,
agent, benchmark score or generated patch may deploy a model by itself.

## Operational sequence for advanced capabilities

- **Portable assistant:** finish the Python control plane, authenticated desktop/CLI/web
  parity, owner-scoped storage, device lifecycle, task recovery and installation/update flow.
- **Production operations:** prove database migrations and roles, TLS/secrets, monitoring,
  backups and restore drills, release provenance, incident response and recovery.
- **Measured intelligence:** ship reproducible benchmark runners, provenance-bearing
  evaluation sets, memory/retrieval quality metrics, latency/resource profiles and
  model-regression gates.
- **Optional acceleration:** profile representative workloads first; introduce Rust,
  C++/CUDA, Triton, JAX or Mojo/MAX only with a demonstrated benefit and tested fallback.
- **Long-horizon research:** isolate interpretability, robustness, oversight and
  scalable-evaluation work from production permissions and private user data.

A release is production-ready only when the packaged application passes its exact-release
acceptance suite on supported targets and its operational controls have been exercised.
A roadmap, configured provider, green unit-test workflow or large agent catalog alone is
not production-readiness evidence.
