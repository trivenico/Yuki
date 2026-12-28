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
