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
