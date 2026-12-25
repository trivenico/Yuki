# Yuki intelligence research and engineering roadmap

**Status:** research plan; capabilities are not self-certified.  
**Canonical entrypoint:** `python main.py` / installed `yuki` command.  
**Current inspection date:** 25 December 2026.

## 1. Current evidence boundary

Yuki has model-independent foundations for deterministic planning, durable task orchestration, approval and permission boundaries, provider-independent runtime composition, and consent-gated owner memory. These are architectural foundations, not evidence of general intelligence.

The read-only commands below expose the current provider/configuration view and the dimensions that need measurement:

- `python main.py intelligence status`
- `python main.py intelligence benchmarks`

The benchmark catalog currently defines nine dimensions. Every dimension is deliberately `not_assessed` with a null score until reproducible evidence exists:

1. Reasoning and analysis
2. Learning and adaptation
3. Memory and retrieval
4. Processing performance
5. Decision quality
6. Problem solving and planning
7. Creativity and innovation
8. Human benefit and impact
9. Robustness, oversight and corrigibility

A model/provider being configured, a specialist profile existing, or a test passing is not proof of AGI or ASI. No current status command should claim either.

## 2. How Yuki should learn from everyday use

The near-term learning loop is **not** silent or automatic foundation-model retraining. It is a privacy- and consent-controlled application learning system:

1. Capture only the minimum structured task outcome needed for improvement.
2. Keep user memory, preferences, task history and model-training consent separate.
3. Scope memory and feedback to the authenticated owner.
4. Preserve provenance, retention and deletion semantics.
5. Derive advisory insights and candidate workflow improvements from consented evidence.
6. Evaluate each candidate against a versioned, held-out benchmark and a no-learning baseline.
7. Require review and explicit approval before applying changes or expanding permissions.
8. Keep rollback and regression evidence for every accepted change.

Conversation memory and retrieval can make responses more context-aware without changing model weights. Actual fine-tuning, if ever introduced, must be a distinct opt-in pipeline with dataset lineage, privacy review, reproducibility, evaluation, and rollback.

## 3. Engineering milestones

### M0 — Reliable foundations

- Complete owner isolation, consent, memory provenance, deletion and recovery.
- Complete durable task orchestration, bounded planning, cancellation and idempotency.
- Keep tools and external actions behind typed authorization and approval boundaries.
- Record exact software, model, provider and hardware versions for evaluations.

**Exit evidence:** security and lifecycle tests, restart/fault-injection tests, owner-isolation tests, and production release gates.

### M1 — Measurable intelligence loop

- Build held-out task suites for planning, coding, research, memory recall and multi-step execution.
- Measure task success using independently verifiable outcomes rather than keyword-only checks.
- Track calibration, unsupported-claim rate, appropriate abstention and cost per verified task.
- Compare feedback-enabled behavior against a no-feedback baseline.
- Add regression detection, bounded retries and safe replanning only for operations known to be idempotent.

**Exit evidence:** immutable benchmark definitions, reproducible reports, confidence intervals, provenance and independent review.

### M2 — Stronger memory and personalization

- Add source-grounded retrieval, freshness and contradiction handling.
- Evaluate precision, recall, citation accuracy and stale-memory rate.
- Verify cross-owner isolation and deletion across live stores, backups and key material.
- Let users inspect, correct and remove learned preferences.

**Exit evidence:** measured retrieval quality and complete deletion/recovery evidence, not just storage tests.

### M3 — Performance and heterogeneous compute

Use the simplest runtime that meets measured performance and reliability goals. Add specialized languages only where profiling demonstrates a real bottleneck or isolation requirement.

| Technology | Appropriate Yuki use | Adoption gate |
|---|---|---|
| Python | Application orchestration, APIs, evaluation, AI/ML integration | Default implementation language |
| TypeScript | Web workspace, desktop/web interfaces, typed frontend contracts | UI/API contract tests |
| Rust | High-assurance native components, safe parsers, resource/IPC boundaries | Stable interface, threat model and cross-platform CI |
| C++ | Existing native inference/runtime integrations and performance-critical libraries | Profiled bottleneck and reproducible benchmark |
| CUDA C++ | GPU kernels for supported NVIDIA deployments | Kernel-level speedup with numerical and safety parity |
| Triton | Specialized GPU kernels and fused tensor operations | Benchmarked advantage over maintained framework kernels |
| JAX | Research experiments, differentiable optimization and model-side evaluation | Reproducible experiment and supported deployment path |
| Mojo / MAX | Experimental high-performance kernels or inference integration | Maturity, portability and measurable benefit review |

Do not introduce a multi-language stack merely for novelty. Every native extension needs bounded inputs, explicit ownership/lifetime rules, a fallback path, packaging tests and supported-platform CI.

**Exit evidence:** p50/p95 latency, throughput, CPU/RAM/VRAM peaks, cancellation latency, quality parity and total operating cost on declared hardware.

### M4 — Better decisions and problem solving

- Use explicit plans with typed dependencies, budgets and risk levels.
- Distinguish reversible from irreversible side effects.
- Verify preconditions immediately before actions.
- Replan after verified failures without replaying uncertain side effects.
- Escalate high-impact, ambiguous or irreversible decisions for human approval.
- Evaluate decision accuracy, evidence support, calibration and policy violations.

**Exit evidence:** held-out multi-step tasks, adversarial tests, fault injection and human-reviewed outcomes.

### M5 — Creativity and human benefit

- Evaluate novelty, usefulness, feasibility and factual grounding through blinded review.
- Measure user-confirmed time saved, task completion, error reduction and accessibility outcomes.
- Measure adverse outcomes and privacy impact, not engagement alone.

**Exit evidence:** opt-in measurement, baseline comparison and independent impact review.

### M6 — Long-horizon AGI/ASI research

AGI and ASI are open research ambitions, not product labels or promises. Research should investigate generalization, continual adaptation, long-horizon planning, robust memory, efficient reasoning, tool reliability, interpretability, oversight and corrigibility.

Any future claim requires a declared operational definition, independent evaluation across diverse held-out domains, adversarial assessment, reproducible evidence and external scrutiny. Passing a finite benchmark cannot prove general intelligence or superintelligence.

## 4. Safety and promotion policy

- Benchmark scores never automatically promote a model, change permissions or expand autonomy.
- High-impact actions require human approval and auditable evidence.
- Unknown, stale or contradictory evidence must remain unknown; do not manufacture scores.
- Provider health/status reporting must not silently make network requests or execute tools.
- User data is not training data by default.
- Model/provider changes require licensing, security, compatibility, privacy and rollback review.
- Production readiness is a release-gate decision backed by exact-head CI and deployment evidence, not a roadmap checkbox.

## 5. Current implementation pointers

- `intelligence/status.py`: read-only, secret-filtered status; no provider probes or AGI/ASI claim.
- `intelligence/benchmark_catalog.py`: nine unscored capability dimensions and conservative promotion policy.
- `yuki_cli.py`: lazy `intelligence status` and `intelligence benchmarks` commands.
- `main.py`: remains the canonical lightweight dispatcher.
- `evaluation/`: versioned benchmarks, bounded evaluation and persistent evaluation reports.
- `learning/`: consent-aware owner-scoped experience and advisory improvement foundations.

This document describes intended research and measurable engineering work. It does not certify that all milestones are implemented or that Yuki is production-ready.
